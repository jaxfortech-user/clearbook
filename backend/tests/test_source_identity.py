import unittest
from types import SimpleNamespace
from app.services.party_resolution import resolve_side, reconcile_note, classify_invoice_direction, reviewed_identity
from app.api.v1.parties import PartyInput
from app.services.master_proposals import group_hint
from app.services.invoice_party_setup import source_details_match

OUR = "123456789012345"
OTHER = "987654321098765"
TEXT = f"""Orchid Imports Ltd
Warehouse 7, Industrial Area, Sharjah, UAE / TRN {OTHER}
Tax invoice
Bill to
Nimbus Group LLC
Suite 4, Waterfront, Ajman, UAE / TRN {OUR}"""


class SourceIdentityTests(unittest.TestCase):
    def test_customer_recipient_heading_in_both_directions(self):
        text = TEXT.replace("Bill to", "Customer / recipient")
        for trn, role, side in [(OUR, "buyer", "supplier_invoice"),
                                (OTHER, "issuer", "our_sales_invoice")]:
            self.assertEqual(resolve_side(text, trn)["role"], role)
            result = classify_invoice_direction(
                {"document_type": "sales_invoice", "source_text": text}, trn)
            self.assertEqual(result["verified_declared_side"], side)
        self.assertIsNone(resolve_side(text, "111111111111111")["role"])

    def test_multiple_companies_and_directions(self):
        for company, name, street, city in [
            (OUR, "Orchid Imports Ltd", "Warehouse 7, Industrial Area", "Sharjah"),
            (OTHER, "Nimbus Group LLC", "Suite 4, Waterfront", "Ajman")
        ]:
            r = resolve_side(TEXT, company)
            self.assertEqual((r["counterparty_name"], r["counterparty_address"], r["counterparty_city"]),
                             (name, street, city))
            draft = dict(name=name, address=street, city=city, country="UAE", trn=r["counterparty_trn"])
            doc = SimpleNamespace(extracted_data={"source_text": TEXT})
            self.assertTrue(source_details_match(doc, draft))
            self.assertFalse(source_details_match(doc, dict(draft, address="Other office")))

    def test_no_cross_company_guess(self):
        self.assertFalse(resolve_side(TEXT, "111111111111111")["role"])
        self.assertFalse(resolve_side(TEXT + "\nTRN 111111111111111", OUR)["role"])
        self.assertFalse(resolve_side(TEXT.split("\n",1)[1], OUR)["role"])

    def test_address_cannot_be_party(self):
        with self.assertRaises(ValueError):
            PartyInput(name="Shop 89, Business Park, Delhi, India /", address="Shop 89",
                       city="Delhi", country="India", kind="supplier")

    def test_verified_model_fields_and_reviewed_name(self):
        data = dict(document_type="sales_invoice", source_text=TEXT.replace("Suite 4, Waterfront, Ajman, UAE / ", ""),
                    buyer_trn=OUR, buyer_name="Nimbus Group LLC", buyer_address="Office 3")
        r = classify_invoice_direction(data, OTHER)
        self.assertEqual(r["buyer_address"], "Office 3")
        doc = SimpleNamespace(corrections={"buyer_name":"Nimbus Group L.L.C."})
        self.assertEqual(reviewed_identity(doc,r["party_resolution"])["counterparty_name"],"Nimbus Group L.L.C.")
        doc.corrections["buyer_trn"] = OTHER
        self.assertFalse(reviewed_identity(doc,r["party_resolution"])["role"])

    def test_notes_preserve_conflicts_and_manual_changes(self):
        for kind in ("receipt_note", "delivery_note"):
            company = OUR if kind == "receipt_note" else OTHER
            data = dict(document_type=kind, vendor_trn="0"+OTHER, buyer_trn="0"+OUR,
                        source_text=TEXT, trn_review=[{"field":"vendor_trn"}])
            fixed = reconcile_note(data, company)
            self.assertEqual((fixed["vendor_trn"], fixed["buyer_trn"], fixed["trn_review"]), (OTHER,OUR,[]))
            self.assertEqual(fixed["model_values"]["vendor_trn"],"0"+OTHER)
            for change in [dict(source_text=""),dict(corrected_fields=["buyer_trn"]),
                           dict(vendor_trn="111111111111111"),dict(buyer_trn="1122334455667788")]:
                self.assertTrue(reconcile_note(dict(data,**change), company)["trn_review"])

    def test_duplicate_tax_id_and_short_reading(self):
        from scripts.refresh_documents import refresh
        data = dict(document_type="delivery_note", source_text=TEXT, vendor_trn=OTHER,
                    buyer_trn=OUR[:-1], buyer_gstin=OUR, trn_review=[dict(field="buyer_trn")],
                    intelligence=dict(profile={}, fields=[], issues=["buyer_gstin: Check GSTIN","Other"]))
        fixed = refresh(data, OTHER, {}, {})
        self.assertEqual(fixed["buyer_trn"], OUR)
        self.assertIsNone(fixed["buyer_gstin"])
        self.assertEqual(fixed["model_values"]["buyer_gstin"], OUR)
        self.assertIn("Other", fixed["intelligence"]["issues"])
        self.assertNotIn("buyer_gstin: Check GSTIN", fixed["intelligence"]["issues"])
        self.assertEqual(refresh(fixed, OTHER, {}, {}), fixed)
        for gst in ("27ABCDE1234F1Z5", "invalid"):
            self.assertEqual(reconcile_note(dict(data,buyer_gstin=gst), OTHER)["buyer_gstin"], gst)
        self.assertEqual(refresh(data, OTHER, {"buyer_trn":OUR[:-1]}, {})["buyer_trn"], OUR[:-1])

    def test_existing_groups_and_unknown_items(self):
        catalog={"stock_groups":["Office Supplies"], "stock_items":[{"name":"Document tray A4","parent":"Office Supplies"}]}
        self.assertEqual(group_hint("Document tray",catalog)[0],"Office Supplies")
        self.assertEqual(group_hint("Unknown goods",catalog)[0],"Primary")
