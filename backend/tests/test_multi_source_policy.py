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
        self.assertEqual(result["candidates"],{"vat_rate":12,"tax_registered":True,"currency":"EUR"})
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
        self.assertEqual(after["candidates"],{"vat_rate":12,"tax_registered":True,"currency":"EUR"})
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

    def test_supporting_roles_are_independent_of_invoice_fields(self):
        docs = [doc("a"),doc("b")]
        for kind in ("receipt","payment_voucher","purchase_order","journal_voucher","delivery_note"):
            item = doc(kind)
            item.document_type = kind
            item.extracted_data = dict(source_text_method="pdf_text", buyer_trn=COMPANY,
                vendor_trn="ZZ987654",source_text=f"{kind}\nIssued by\nIssued to\nTRN: {COMPANY}\nTRN: ZZ987654")
            docs.append(item)
        evidence = summarize(docs,COMPANY)
        self.assertEqual(evidence["issues"],{"supporting_document":5})
        self.assertEqual(evidence["sources"][-1]["document_roles"],["issuer"])
        result = project(self.client,None,evidence)
        self.assertEqual(result["candidates"],{"vat_rate":12,"tax_registered":True,"currency":"EUR"})
        self.assertEqual(result["fields"]["vat_rate"]["confidence"],"corroborated")
        self.assertTrue(result["fields"]["vat_rate"]["review_required"])
        self.assertNotIn("vat_rate",result["effective_policy"])
        self.assertNotIn(COMPANY,str(result))

    def test_payer_recipient_and_buyer_roles(self):
        for heading,role in [("Paid by","payer"),("Paid to","payee"),("Issued to","recipient"),
                             ("Supplier","supplier"),("Buyer","buyer")]:
            item = observation(dict(source_text_method="pdf_text",
                source_text=f"{heading}\nTRN: {COMPANY}"),COMPANY,"payment_voucher")
            self.assertEqual(item["document_roles"],[role])
        ambiguous = observation(dict(source_text_method="pdf_text",
            source_text=f"Paid by\nTRN: {COMPANY}\nPaid to\nTRN: {COMPANY}"),COMPANY,"receipt")
        self.assertEqual(ambiguous["document_roles"],[])

    def test_conflicting_tax_sources_and_truncated_sets_remain_blocked(self):
        for kind,changes,reason in [
            ("payment_voucher",{"vat_rate":13},"tax_scope_conflict"),
            ("unknown",{},"tax_scope_conflict"),
            ("purchase_invoice",{},"direction_conflict"),
            ("sales_invoice",{"buyer_trn":COMPANY},"identity_conflict"),
            ("sales_invoice",{"vat_rate":13},"rate_conflict"),
            ("sales_invoice",{"invoice_number":"one"},"reference_conflict")]:
            bad = doc("bad",**changes)
            bad.document_type = kind
            sample = summarize([doc("one"),doc("two"),bad],COMPANY)
            result = project(self.client,None,sample)
            self.assertIn(reason,result["rate_evidence"]["rate_blockers"])
            if reason=="identity_conflict":
                self.assertIn("tax ID",sample["sources"][-1]["detail"])
            self.assertFalse(result["candidates"])
        sample = summarize([doc("one"),doc("two")],COMPANY,truncated=True)
        self.assertFalse(project(self.client,None,sample)["candidates"])

    def test_a_supporting_record_that_prints_the_invoice_rate_agrees(self):
        from types import SimpleNamespace
        fee = lambda rate: SimpleNamespace(id="fee", file_name="fee.pdf", document_type="bank_charges_voucher", content_hash="fee",
            extracted_data=dict(source_text_method="pdf_text", vat_amount=2.5, vat_rate=rate,
                                source_text=f"Monthly account fee\nNet amount AED\nVAT {rate}% AED\nTotal AED\n50.00\n2.50\n52.50"))
        rate = float(next(iter(summarize([doc("one"),doc("two")],COMPANY)["rates"])))
        good = summarize([doc("one"),doc("two"),fee(int(rate))],COMPANY)
        self.assertNotIn("tax_scope_conflict",good["issues"])
        self.assertEqual(project(self.client,None,good)["candidates"]["vat_rate"],rate)
        for docs in ([doc("one"),doc("two"),fee(int(rate)+1)], [fee(int(rate))]):
            self.assertEqual(summarize(docs,COMPANY)["issues"]["tax_scope_conflict"],1)

    def test_cached_registration_expires_and_cannot_supply_rate(self):
        from app.services.autonomous_policy import tax_identity_key, suggestions
        self.client.tally_setup = dict(company_guid="g",catalog=dict(company_guid="g",
            company="Company",synced_at=NOW.isoformat(),policy_facts={"tax_registered":True,
            "registration_until":"2001-01-01","vat_rate":17,"currency":"NZD"},
            policy_tax_identity=tax_identity_key(COMPANY)))
        self.assertEqual(suggestions(self.client,NOW),{"currency":"NZD","tax_identity_mismatch":True})

    def test_field_isolation_and_statutory_conflict(self):
        from app.services.autonomous_policy import tax_identity_key
        facts = {"currency_evidence_conflict":True}
        self.client.tally_setup = dict(company_guid="g",catalog=dict(company_guid="g",
            company="Company",synced_at=NOW.isoformat(),policy_facts=facts,
            policy_tax_identity=tax_identity_key(COMPANY)))
        sample = summarize([doc("one"),doc("two")],COMPANY)
        result = project(self.client,None,sample)
        self.assertEqual(result["fields"]["currency"]["status"],"conflict")
        self.assertEqual(result["candidates"],{"vat_rate":12,"tax_registered":True})
        facts["tax_identity_mismatch"] = True
        self.assertFalse(project(self.client,None,sample)["candidates"])

    def test_explicit_currency_and_dated_statutory_history(self):
        xml = """<COMPANY><CURRENCYNAME>?</CURRENCYNAME><BASECURRENCYCODE>NZD</BASECURRENCYCODE>
        <ISVATENABLED>Yes</ISVATENABLED>
        <VATREGISTRATION.LIST><REGISTRATIONDATE>20150101</REGISTRATIONDATE>
        <DEREGISTRATIONDATE>20170101</DEREGISTRATIONDATE><TRN>OLD12345</TRN></VATREGISTRATION.LIST>
        <VATREGISTRATION.LIST><REGISTRATIONDATE>20180101</REGISTRATIONDATE>
        <REGISTRATIONNUMBER>AB123456</REGISTRATIONNUMBER></VATREGISTRATION.LIST></COMPANY>"""
        self.assertEqual(tally_facts(fromstring(xml),COMPANY),{"currency":"NZD","tax_registered":True})
        for bad in ("29990101","invalid"):
            self.assertTrue(tally_facts(fromstring(xml.replace("20170101",bad)),COMPANY)["tax_identity_mismatch"])
        self.assertTrue(tally_facts(fromstring(xml),"OTHER1")["tax_identity_mismatch"])
        self.assertEqual(tally_facts(fromstring('<COMPANY><BASECURRENCY ISOCODE="PLN"/></COMPANY>')),{"currency":"PLN"})
        self.assertEqual(tally_facts(fromstring('<COMPANY><CURRENCYNAME>?</CURRENCYNAME></COMPANY>')),{})

    async def test_currency_code_requires_matching_master(self):
        company=fromstring("<COMPANY><GUID>g</GUID><CURRENCYNAME>?</CURRENCYNAME></COMPANY>")
        row=fromstring('<CURRENCY><ISOCODE>NOK</ISOCODE></CURRENCY>')
        gateway=NS(collection=AsyncMock(return_value=[row]),object=AsyncMock(return_value=company))
        self.assertEqual(await discover_facts(gateway,company,self.client),{})
        row.set("ISBASECURRENCY","Yes")
        self.assertEqual(await discover_facts(gateway,company,self.client),{"currency":"NOK"})
