import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from xml.etree.ElementTree import fromstring

from app.services.autonomous_policy import discover_facts, tally_facts, document_rates
from app.services.policy_evidence import vat_cells, observation, summarize, project, recheck

COMPANY = "AB123456"
NOW = datetime.now(timezone.utc)


def invoice(ref, rate=12, currency="EUR"):
    text = f"""Invoice {ref}
Supplier
Bill to
Seller Ltd
VAT ID: {COMPANY}
Customer Ltd
VAT ID: ZZ987654
Description
Quantity
Unit price {currency}
VAT %
Net {currency}
Service
2
50.00
{rate}
100.00
Subtotal
{currency} 100.00
VAT
{currency} {rate}
Total
{currency} {100 + rate}"""
    return dict(source_text_method="pdf_text",source_text=text,invoice_number=ref,
                vendor_trn=COMPANY,buyer_trn="ZZ987654",vat_rate=rate,currency=currency,
                subtotal=100,vat_amount=rate,total_amount=100+rate)


def doc(ref, **changes):
    return NS(id=ref,client_id="c",tenant_id="t",status="extracted",updated_at=NOW,
              extracted_data={**invoice(ref),**changes})


class MultiSourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = NS(id="c",tenant_id="t",trn=COMPANY,tally_setup={},tally_company="Company")

    def test_table_and_structured_values(self):
        data = invoice("one", 7.5, "CHF")
        result = observation(data,COMPANY)
        self.assertEqual(result["rates"],[7.5])
        self.assertEqual(result["methods"],["structured","table"])
        self.assertEqual(result["role"],"issuer")
        self.assertEqual(observation(data,"ZZ987654")["role"],"buyer")
        self.assertEqual(document_rates(data,COMPANY),[7.5])
        self.assertEqual(document_rates(invoice("zero",0),COMPANY),[0])

    def test_legacy_text_without_extracted_amounts(self):
        self.assertEqual(document_rates(dict(source_text=invoice("one")["source_text"],
            source_text_method="pdf_text",currency="EUR"),COMPANY),[12])

    def test_coordinate_binding(self):
        def row(x,y,t):
            return dict(page=1,box=[x,y,.06,.02],text=t)
        rows = [row(.4,.1,"VAT %"),row(.4,.2,"12"),row(.6,.2,"100"),
                row(.2,.3,"Subtotal"),row(.4,.4,"77"),row(.6,.4,"99")]
        cells = vat_cells(rows)
        self.assertEqual([r["rate"] for r in cells],["12"])
        data = invoice("one")
        data["source_text"]=data["source_text"].replace("Quantity","Units")
        self.assertEqual(document_rates(data,COMPANY),[])
        self.assertEqual(document_rates(dict(data,policy_vat_cells=cells),COMPANY),[12])
        self.assertEqual(vat_cells([rows[0],rows[2]]),[])

    def test_reject_conflicts_and_unreliable_source(self):
        for change in [dict(vat_rate=11),dict(total_amount=111),dict(vat_amount=9),dict(subtotal=91),
                       dict(vendor_trn="ZZ987654"),dict(buyer_trn=COMPANY),dict(source_evidence_review=True),
                       dict(line_items=[dict(vat_rate=8)]),dict(source_text_method="textract"),
                       dict(vat_rate="NaN"),dict(policy_vat_cells=[dict(rate=2)])]:
            with self.subTest(change=change):
                self.assertEqual(document_rates({**invoice("one"),**change},COMPANY),[])
        self.assertEqual(document_rates(invoice("one"),"AB12345"),[])

    def test_mixed_rates_reconcile_by_line(self):
        data=invoice("mixed")
        data.pop("vat_rate")
        data["source_text"]=data["source_text"].replace("2\n50.00\n12\n100.00",
            "1\n50.00\n10\n50.00\nItem B\n1\n50.00\n14\n50.00")
        self.assertEqual(document_rates(data,COMPANY),[10,14])

    def test_no_inference_or_duplicate_votes(self):
        one,two=doc("one"),doc("two")
        dup=doc("dup",**one.extracted_data)
        sample=summarize([one,dup],COMPANY)
        self.assertEqual(sample["issues"]["duplicate"],1)
        self.assertFalse(project(self.client,None,sample)["candidates"])
        result=project(self.client,None,summarize([one,two],COMPANY))
        self.assertEqual(result["candidates"],{"vat_rate":12})
        self.assertFalse(result["effective_policy"])
        self.assertNotIn("capitalization_threshold",result["unresolved"])
        self.assertNotIn(COMPANY,str(result))
        self.assertEqual(result["rate_evidence"]["currencies"],{"EUR":2})
        self.assertEqual(result["provenance"]["suggested_vat_rate"]["documents"],["one","two"])

    def test_mixed_currencies_and_policy_precedence(self):
        sample=summarize([doc("a"),doc("b",**invoice("b",15,"JPY"))],COMPANY)
        row=NS(policy=dict(tax_registered=True,vat_rate=12,currency="CAD"),revision=2,updated_at=NOW)
        result=project(self.client,row,sample)
        self.assertTrue(result["rate_evidence"]["multiple_rates"])
        self.assertEqual(result["rate_evidence"]["different_issuer_rates"],["15.0"])
        self.assertTrue(result["rate_evidence"]["corroborated"])
        self.assertEqual(result["effective_policy"],row.policy)
        self.assertFalse(result["candidates"])
        self.assertFalse(project(self.client,None,sample)["candidates"])

    def test_version_stable_until_evidence_changes(self):
        def version(docs):
            return project(self.client,None,summarize(docs,COMPANY))["evidence_version"]
        original=version([doc("a")])
        self.assertEqual(original,version([doc("a")]))
        self.assertNotEqual(original,version([doc("a",vat_rate=11)]))
        self.assertNotEqual(original,version([doc("a"),doc("b")]))
        self.client.trn="OTHER1"
        self.assertNotEqual(original,version([doc("a")]))

    async def test_recheck_new_sources_and_isolation(self):
        first,second=doc("a"),doc("b")
        wrong=doc("other")
        wrong.tenant_id="other"
        db=AsyncMock()
        before=await recheck(db,self.client,[first,wrong])
        self.assertFalse(before["candidates"])
        after=await recheck(db,self.client,[first,second,wrong])
        self.assertEqual(after["candidates"],{"vat_rate":12})
        second.status="archived"
        self.assertFalse((await recheck(db,self.client,[first,second]))["candidates"])

    async def test_explicit_currency_and_statutory_record(self):
        company=fromstring("""<COMPANY><GUID>g</GUID><CURRENCYNAME>?</CURRENCYNAME>
        <ISVATENABLED>True</ISVATENABLED><VATREGISTRATIONDETAILS.LIST>
        <VATREGDATE>20210101</VATREGDATE><VATTRN>AB123456</VATTRN>
        <VATSTANDARDRATE>7,5%</VATSTANDARDRATE></VATREGISTRATIONDETAILS.LIST></COMPANY>""")
        currency=fromstring('<CURRENCY ISBASECURRENCY="1"><FORMALNAME>Canadian Dollar</FORMALNAME></CURRENCY>')
        gateway=NS(collection=AsyncMock(return_value=[currency]),object=AsyncMock(return_value=company))
        trace={}
        facts=await discover_facts(gateway,company,self.client,trace)
        self.assertEqual(facts,dict(currency="CAD",tax_registered=True,vat_rate=7.5))
        self.assertEqual(trace["currency_lookup"],"currency_master")
        self.assertNotIn(COMPANY,str(trace))
        self.assertTrue(tally_facts(company,"OTHER1")["tax_identity_mismatch"])
        company.append(fromstring("<VATREGISTRATION.LIST/>"))
        self.assertTrue(tally_facts(company,COMPANY)["tax_identity_mismatch"])
