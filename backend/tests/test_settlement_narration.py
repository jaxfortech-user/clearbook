import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from app.services.ai_extraction_service import suggest_voucher_entries, _build_narration
from app.services.settlement_narration import corrected_draft_narration
from app.api.v1.vouchers import submit_voucher


class SettlementNarrationTests(unittest.TestCase):
    def source(self, kind="receipt"):
        return dict(document_type=kind, document_number="RC-55", document_date="2026-05-14",
                    vendor_name="Our Company", buyer_name="Customer LLC", total_amount=1134,
                    bank_account="Operating Bank", settles_invoice_number="SI-44")

    def test_receipt_uses_customer_and_settled_bill(self):
        result = suggest_voucher_entries(self.source(), own_company="Our Company")
        self.assertEqual(result["narration"],
                         "Receipt #RC-55 from Customer LLC dated 2026-05-14 against invoice SI-44")
        self.assertEqual(result["entries"][1]["ledger_name"], "Customer LLC")

    def test_payment_uses_payee_not_payer(self):
        data = {**self.source("payment_voucher"), "vendor_name": "Supplier LLC",
                "buyer_name": "Our Company", "document_number": "PAY-9"}
        result = suggest_voucher_entries(data, own_company="Our Company")
        self.assertEqual(result["narration"],
                         "Payment #PAY-9 to Supplier LLC dated 2026-05-14 against invoice SI-44")

    def test_source_text_bill_fallback_is_in_narration(self):
        data = {**self.source(), "settles_invoice_number": None,
                "source_text": "Against invoice INV-123"}
        result = suggest_voucher_entries(data)
        self.assertIn("against invoice INV-123", result["narration"])
        self.assertEqual(result["entries"][1]["bill_ref"], "INV-123")

    def test_sales_names_customer_and_purchase_names_supplier(self):
        self.assertIn("to Customer LLC", _build_narration(self.source("sales_invoice")))
        self.assertIn("from Our Company", _build_narration(self.source("purchase_invoice")))

    def test_no_party_or_bill_does_not_invent_them(self):
        data = {**self.source(), "buyer_name": None, "settles_invoice_number": None}
        self.assertEqual(_build_narration(data), "Receipt #RC-55 dated 2026-05-14")

    def test_legacy_repair_preserves_custom_posted_and_changed_party(self):
        voucher = NS(voucher_type="Receipt", status="draft", bill_ref="SI-44",
                     narration="Receipt #RC-55 from Our Company dated 2026-05-14",
                     ledger_entries=[dict(ledger_name="Customer LLC", is_debit=False)])
        self.assertIn("from Customer LLC", corrected_draft_narration(voucher, self.source()))
        for field, value in (("narration", "Customer payment received - reviewed"),
                             ("status", "posted_to_tally"),
                             ("ledger_entries", [dict(ledger_name="Another Customer", is_debit=False)])):
            changed = NS(**{**vars(voucher), field: value})
            self.assertIsNone(corrected_draft_narration(changed, self.source()))


class DraftSubmissionNarrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_draft_is_repaired_and_audited_on_submit(self):
        data = SettlementNarrationTests().source()
        voucher = NS(id="voucher", tenant_id="firm", client_id="company", document_id="doc",
                     voucher_type="Receipt", status="draft", bill_ref="SI-44",
                     narration="Receipt #RC-55 from Our Company dated 2026-05-14",
                     ledger_entries=[dict(ledger_name="Customer LLC", is_debit=False)])
        source = NS(extracted_data=data, corrections={})
        db = NS(execute=AsyncMock(side_effect=[NS(scalar_one_or_none=lambda: voucher),
                                               NS(scalar_one_or_none=lambda: source)]),
                commit=AsyncMock(), refresh=AsyncMock())
        user = NS(tenant_id="firm", role="ca_admin", email="ca@example.test")
        with patch("app.api.v1.vouchers.audit_log", AsyncMock()) as audit, \
             patch("app.api.v1.vouchers._voucher_to_dict", side_effect=lambda v: vars(v)):
            result = await submit_voucher("voucher", db, user)
        self.assertEqual(result["status"], "pending_approval")
        self.assertIn("from Customer LLC", result["narration"])
        self.assertEqual(audit.await_args.args[3], "narration_generated")
        self.assertEqual(audit.await_args.kwargs["tenant_id"], "firm")
        db.commit.assert_awaited_once()
