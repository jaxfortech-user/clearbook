import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.document_intelligence import assess, enhance, inspect_source, normal
from app.services.document_memory import derive, text_route
from app.services.intelligence_metrics import price, counters, add


class DocumentIntelligenceTests(unittest.TestCase):
    def test_stored_date_refresh_preserves_other_warnings(self):
        from scripts.refresh_documents import recheck_dates
        data = dict(document_date="2026-05-03", source_text="Date 3 May 2026",
                    overall_confidence=.95, intelligence={
                        "profile": {"format": "scan"},
                        "fields": [{"field": "document_date", "reason": "No exact source match"},
                                   {"field": "vendor_trn", "reason": "Check tax number"}],
                        "issues": ["document_date: No exact source match", "vendor_trn: Check tax number"],
                        "blocked": True})
        result = recheck_dates(data)
        self.assertEqual(result["intelligence"]["issues"], ["vendor_trn: Check tax number"])
        self.assertTrue(result["intelligence"]["blocked"])
        self.assertEqual(result["intelligence"]["fields"][0]["strength"], 95)
        self.assertEqual(data["intelligence"]["fields"][0]["reason"], "No exact source match")
        self.assertEqual(recheck_dates({**data, "overall_confidence": .5})["intelligence"],
                         data["intelligence"])

    def test_unpadded_textual_dates_match_only_the_same_day(self):
        for source, matched in (("Date 3 May 2026", True),
                                ("Date 03 May 2026", True),
                                ("Date 3 September 2026", False),
                                ("Date 13 May 2026", False),
                                ("Date 3 May 2025", False)):
            result = assess(dict(source_text=source, document_date="2026-05-03"), {}, [])
            field = next(row for row in result["fields"] if row["field"] == "document_date")
            self.assertEqual(bool(field["evidence"]), matched, source)

    def test_mixed_script_and_local_digits(self):
        self.assertEqual(normal("\u0967\u0968.\u0969"), "12.3")
        text = "Invoice A-7\n\u0627\u0644\u0645\u062c\u0645\u0648\u0639 \u0661\u0662\u066b\u0665\u0660\n\u092c\u093f\u0932"
        result = assess(dict(source_text=text, total_amount=12.50, mixed_writing=True),{},[])
        self.assertEqual(result["profile"]["scripts"], ["Latin","Arabic","Devanagari"])
        self.assertEqual(result["fields"][0]["strength"],100)
        self.assertTrue(result["issues"])

    def test_multiple_invoices_and_single_continuation(self):
        for second, blocked in (("77",False),("78",True)):
            report = assess(dict(document_type="sales_invoice", source_text="Invoice no: 77\nInvoice no: "+second),{},[])
            self.assertEqual(report["blocked"], blocked)

    def test_no_substring_or_high_confidence_override(self):
        result = assess(dict(source_text="Ref 1178\nPrice 120.30", document_number="117", total_amount=20.30,
                             overall_confidence=.999),{},[])
        self.assertEqual([x["strength"] for x in result["fields"]],[0,0])

    def test_decimal_sentence_and_negative_sign(self):
        for source, matched in (("Invoice total 800.00. Paid.",True), ("Total -800.00",False), ("Total 1,800.00",False)):
            result=assess(dict(source_text=source,total_amount=800),{},[])
            self.assertEqual(bool(result["fields"][0]["evidence"]),matched)

    def test_bad_math_and_low_ocr(self):
        src = "Item 8 6 45 50 10 55"
        data = dict(source_text=src,document_type="purchase_invoice",subtotal=50,vat_amount=10,
                    total_amount=55,line_items=[dict(description="Item",quantity=8,unit_price=6,amount=45)])
        result = assess(data,{},[dict(page=2,text=src,confidence=72)])
        errors = str(result["issues"])
        for phrase in ("quantity, price", "line totals", "Subtotal", "Unclear reading"):
            self.assertIn(phrase,errors)
        self.assertEqual(result["fields"][-1]["evidence"]["page"],2)

    def test_layout_rotation_and_missing_page(self):
        import fitz
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"new.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text((80,95),"From Green Hill Materials Pvt Ltd")
                page.set_rotation(90)
                pdf.new_page()
                pdf.save(path)
            profile, rows = inspect_source(path)
            self.assertEqual(profile["format"],"mixed")
            self.assertEqual(rows[0]["page"],1)
            self.assertTrue(all(0<=n<=1 for n in rows[0]["box"]))

    def test_exif_rotation_does_not_change_upload(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"receipt.jpg"
            exif=Image.Exif()
            exif[274]=6
            Image.new("RGB",(400,250),"white").save(path,exif=exif)
            before=path.read_bytes()
            _, quality=enhance(path)
            self.assertEqual(quality["size"],[250,400])
            self.assertTrue(quality["low_contrast"])
            self.assertEqual(before,path.read_bytes())

    def test_history_identity_layout_conflict_and_no_amount_reuse(self):
        profile=dict(layout="one",pages=1,format="digital",writing="print",route="vision")
        row=dict(document_type="purchase_invoice",vendor_name="Unfamiliar Company",
                 vendor_trn="123456789012345",line_items=[dict(description="Cylinder",unit="pcs")],
                 intelligence=dict(profile=profile),total_amount=897)
        source="Unfamiliar Company 123456789012345 Cylinder "+"sample text "*9
        def entry(i,name):
            return (str(i),row,{},[dict(name=name,unit="pcs")],[],row["vendor_name"])
        records=[entry(1,"Part"),entry(2,"Part")]
        memory=derive(records,source,profile,row)
        self.assertEqual(memory["suggestions"][0]["name"],"Part")
        self.assertNotIn("897",str(memory))
        self.assertTrue(text_route(profile,memory,source))
        self.assertFalse(text_route({**profile,"images":True},memory,source))
        self.assertFalse(text_route(profile,derive(records,source,dict(layout="two")),source))
        self.assertFalse(derive(records,source,profile,{**row,"vendor_trn":"999999999999999"}))
        self.assertFalse(derive(records+[entry(3,"Other")],source,profile,row)["suggestions"])

    def test_one_ai_pass_for_ambiguous_number(self):
        from app.services import ai_extraction_service as ai
        with patch.object(ai,"_extract_once",return_value={"vendor_trn":"123"}) as run:
            self.assertTrue(ai.extract_document("input")["trn_review"])
            run.assert_called_once()

    def test_pricing_and_unknown_rates(self):
        rates=SimpleNamespace(DI_INPUT_USD_PER_MILLION=1,DI_OUTPUT_USD_PER_MILLION=2,
                              DI_ANALYSIS_USD_PER_PAGE=.02,DI_DETECT_USD_PER_PAGE=.01)
        u=dict(input_tokens=1000,output_tokens=500,ocr_type="analysis",ocr_pages=2)
        self.assertEqual(price(u,rates),dict(ai_usd=.002,ocr_usd=.04))
        rates.DI_INPUT_USD_PER_MILLION=None
        counts=counters()
        add(counts,{**u,**price(u,rates)},True)
        self.assertEqual(counts["unpriced"],1)
        self.assertEqual(counts["retries"],1)


class MonthlyReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_customer_content_in_monthly_summary(self):
        from datetime import datetime
        from app.services.intelligence_metrics import report
        class Store:
            async def execute(self, query):
                return SimpleNamespace(all=lambda:[("f","Firm","starter",200000)])
            async def stream(self,query):
                async def rows():
                    for _ in range(2):
                        yield "f","d","extraction_complete",{"usage":dict(ai_usd=.01,ocr_usd=0,input_tokens=20)}
                    yield "f","d","field_corrected",{"previous":"private text"}
                    yield "f","d","source_fields_reviewed",{}
                return rows()
        payload=await report(Store(),datetime(2026,12,1),0)
        self.assertNotIn("private text",str(payload))
        self.assertEqual(payload["count"],1)
        self.assertEqual(payload["reviewed"],1)
        self.assertEqual(payload["unchanged"],0)
        self.assertEqual(payload["total"]["input_tokens"],40)
        self.assertEqual(payload["firms"][0]["retries"],1)
        self.assertEqual(payload["documents"][0]["corrections"],1)
