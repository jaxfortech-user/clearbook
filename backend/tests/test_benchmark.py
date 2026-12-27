import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.accounting_benchmark import main, suite, template
from scripts.benchmark_capture import freeze, observe, provider
from scripts.benchmark_metrics import evaluate, regressions
from scripts.benchmark_schema import Edge, Labels, Plan, Scope, Voucher, canonical, digest, read, write

A,B="1"*64,"2"*64


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.scope=Scope(version=1,tenant="tenant",company="harbour",dataset="blind",
                         catalog="established",sources=[dict(sha256=A,layout="image"),
                                                       dict(sha256=B,layout="digital")])
        self.labels=Labels.model_validate(dict(version=1,scope=digest(self.scope),revision="1",
            stage="current",status="reviewed",author="prep",reviewer="audit",link_stage="suggested",
            journal_stage="original",fields=dict(document_type="text",total_amount="decimal"),
            rows=dict(transactions=dict(reference="text",credit="decimal")),
            documents={
                A:dict(fields=dict(document_type="sales_invoice",total_amount="42.00"),
                       rows=dict(transactions=[]),issues=[],links=[],vouchers=[
                           dict(kind="Sales",date="2026-01-01",currency="NZD",entries=[
                               dict(ledger="Private Receivable",side="debit",amount="42"),
                               dict(ledger="Revenue",side="credit",amount="42")])]),
                B:dict(fields=dict(document_type="bank_statement",total_amount=None),
                       rows=dict(transactions=[dict(reference="008",credit=1),
                                               dict(reference="007",credit="42.00")]),
                       issues=["verify_field"],links=[dict(kind="bank_transaction",target=A,locator="transactions.1")],
                       vouchers=[])}))
        self.a=observe(A,{"document_type":"sales_invoice","total_amount":42,
                          "source_text":"SECRET","confidence_scores":{"total_amount":0.99}})
        self.a.original=[Voucher(kind="Sales",date="2026-01-01",currency="NZD",entries=[
            dict(ledger="Revenue",side="credit",amount="42.0"),
            dict(ledger="Private Receivable",side="debit",amount="42")])]
        self.b=observe(B,dict(document_type="bank_statement",
                              transactions=[dict(reference="008",credit=1),dict(reference="007",credit=42)]))
        self.b.issues=["verify_field"]
        self.b.suggested=[Edge(kind="bank_transaction",target=A,locator="transactions.1")]
        self.snapshot=freeze(self.scope,"current","test","test",[self.b,self.a])

    def score(self):
        return evaluate(self.scope,self.labels,self.snapshot)

    def test_independent_journal_and_link(self):
        report=self.score()
        self.assertTrue(report["passed"])
        self.assertEqual(report["metrics"]["journal_lines"]["correct"],2)
        self.assertNotIn("Private Receivable",json.dumps(report))
        self.assertNotIn("SECRET",self.snapshot.model_dump_json())
        self.assertEqual(report["confidence"][0]["accuracy"],1)
        self.labels.journal_stage="verified"
        self.labels.link_stage="confirmed"
        self.assertEqual(set(self.score()["failed_gates"]),{"vouchers","journal_lines","links"})

    def test_duplicate_and_hallucination(self):
        old=self.score()
        self.b.rows["transactions"].append(self.b.rows["transactions"][0])
        self.b.fields["total_amount"]=0
        self.b.suggested[0].locator="transactions.0"
        self.b.issues=[]
        report=self.score()
        self.assertEqual(report["metrics"]["rows"]["extra"],1)
        self.assertEqual(report["metrics"]["fields"]["extra"],1)
        self.assertIn("digital/links.bank_transaction",regressions(old,report))
        self.assertIn("issues",report["failed_gates"])

    def test_statement_order_and_first_pass_protection(self):
        self.b.rows["transactions"].reverse()
        self.assertEqual(self.score()["metrics"]["rows"]["missing"],2)
        self.labels.stage=self.snapshot.stage="first_pass"
        with self.assertRaises(ValueError):
            self.score()
        for doc in self.labels.documents.values():
            doc.issues,doc.vouchers,doc.links=[],[],[]
        self.a.status="corrected"
        self.assertEqual(self.score()["metrics"]["fields.total_amount"]["correct"],0)

    def test_false_ledger_and_duplicate_voucher(self):
        self.a.original[0].entries[0].ledger="Wrong"
        self.a.original*=2
        report=self.score()
        self.assertEqual(report["metrics"]["journal_lines"]["extra"],3)
        self.assertEqual(report["metrics"]["vouchers"]["missing"],1)
        self.assertEqual(report["metrics"]["vouchers"]["extra"],2)

    def test_currency_and_source_binding(self):
        self.a.original[0].currency="GBP"
        self.assertEqual(self.score()["metrics"]["journal_lines"]["correct"],0)
        self.a.original[0].currency="NZD"
        self.b.original,self.a.original=self.a.original,[]
        self.assertEqual(self.score()["metrics"]["journal_lines"]["correct"],0)

    def test_abstentions_do_not_raise_accuracy(self):
        self.snapshot.documents.pop()
        self.a.fields["total_amount"]=False
        report=self.score()
        self.assertIn("incomplete_snapshot",report["failed_gates"])
        self.assertEqual(report["metrics"]["rows"]["abstained"],2)
        self.assertEqual(report["confidence"][0]["accuracy"],0)
        self.assertEqual(report["exact_documents"],0)

    def test_reviewer_and_scope(self):
        self.labels.reviewer="PREP"
        with self.assertRaises(ValueError):
            self.score()
        self.labels.reviewer="audit"
        self.scope.company="different"
        with self.assertRaises(ValueError):
            self.score()

    def test_no_provenance_and_duplicate_predictions(self):
        self.a.unproven_proposals=1
        self.assertFalse(self.score()["passed"])
        self.snapshot.documents.append(self.a)
        with self.assertRaises(ValueError):
            self.score()

    def test_contract(self):
        for value in ["NaN","Infinity","1e300",True]:
            with self.assertRaises(ValueError):
                canonical(value,"decimal")
        self.assertEqual(canonical("CAFÉ","folded"),canonical("Cafe\u0301","folded"))
        self.assertNotEqual(canonical("007","text"),canonical("7","text"))
        self.assertNotEqual(canonical("0","decimal"),canonical(None,"decimal"))
        data=self.a.original[0].model_dump()
        data["entries"][0]["amount"]="42.001"
        with self.assertRaises(ValueError):
            Voucher.model_validate(data)

    def test_cli(self):
        with TemporaryDirectory() as tmp:
            def path(name):
                return str(Path(tmp)/name)
            write(path("scope"),self.scope)
            write(path("snapshot"),self.snapshot)
            write(path("draft"),self.labels.model_copy(update={"status":"draft","reviewer":""}))
            self.assertEqual(main(["seal","--scope",path("scope"),"--labels",path("draft"),
                                  "--reviewer","audit","--out",path("labels")]),0)
            args=["score","--scope",path("scope"),"--snapshot",path("snapshot"),
                  "--labels",path("labels"),"--pin",digest(self.labels),"--out",path("report")]
            self.assertEqual(main(args),0)
            self.assertEqual(main(args),2)
            args[-1]=path("repeat")
            self.assertEqual(main(args),0)
            self.assertEqual(Path(path("report")).read_bytes(),Path(path("repeat")).read_bytes())
            args[-1]=path("fail")
            args[-3]="0"*64
            self.assertEqual(main(args),2)
            self.assertFalse(Path(path("fail")).exists())
            args[-3]=digest(self.labels)
            self.b.issues=[]
            write(path("bad"),self.snapshot)
            args[4]=path("bad")
            self.assertEqual(main(args),1)

    def test_provider_failure_and_drift(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)/"input"
            folder.mkdir()
            (folder/"001.jpeg").write_bytes(b"fixture")
            scope=Path(tmp)/"scope"
            self.assertEqual(main(["init","--tenant","new","--company","new","--layout","scan",
                                  "--dataset","blind","--catalog","cold","--folder",str(folder),
                                  "--out",str(scope)]),0)
            manifest=read(scope,Scope)
            def fail(_):
                raise RuntimeError("private")
            result=provider(manifest,folder,"local",fail)
            self.assertEqual(result.documents[0].exclusions,["provider_failed"])
            (folder/"001.jpeg").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                provider(manifest,folder,"local",fail)

    def test_unlabelled_template_cannot_pass(self):
        with self.assertRaises(ValueError):
            Labels.model_validate(template(self.scope,"current","prep"))

    def test_partial_extraction_and_layout_threshold(self):
        self.assertEqual(observe(A,{"extraction_coverage":{"complete":False}}).exclusions,
                         ["partial_extraction"])
        self.labels.minimum={"fields":0.65}
        self.a.fields["total_amount"]=99
        self.assertIn("image/fields",self.score()["failed_gates"])

    def test_suite_keeps_cold_and_established_results_separate(self):
        with TemporaryDirectory() as tmp:
            cohorts=[]
            for catalog in ("cold","established"):
                folder=Path(tmp)/catalog
                folder.mkdir()
                self.scope.company=catalog
                self.scope.catalog=catalog
                self.snapshot.scope=self.labels.scope=digest(self.scope)
                if catalog=="established":
                    self.a.original=[]
                write(folder/"scope.json",self.scope)
                write(folder/"snapshot.json",self.snapshot)
                write(folder/"labels.json",self.labels)
                cohorts.append(dict(name=catalog,pin=digest(self.labels)))
            plan=Plan(version=1,release="test",cohorts=cohorts)
            report=suite(plan,tmp)
            self.assertEqual(report["failed_gates"],["established"])
            self.assertEqual(len(report["groups"]),2)
            plan.release="other"
            with self.assertRaises(ValueError):
                suite(plan,tmp)
