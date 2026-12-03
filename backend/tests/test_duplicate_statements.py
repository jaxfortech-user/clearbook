import unittest
from copy import deepcopy
from app.services.bank_statements import transaction_key
from scripts.repair_duplicate_statements import transaction_key as compatible_key, validate


class DuplicateStatementTests(unittest.TestCase):
    def fixture(self):
        keep = dict(id="keep", status="in_progress", tenant_id="tenant", client_id="client", bank_account="bank", period_start="2026-10-01", period_end="2026-10-31", opening_balance=0, statement_balance=10)
        copy = {**keep, "id": "copy"}
        row = dict(transaction_date="2026-10-31", description="Payment", reference="PAY1", debit="20.00", credit="0.00", balance="10.00", is_matched=True, suggested_voucher_id="voucher")
        rows = {"keep": [row], "copy": [deepcopy(row)]}
        return keep, copy, rows

    def test_identical_uploads_validate_without_altering_inputs(self):
        keep, copy, rows = self.fixture()
        before = deepcopy(rows)
        validate(keep, [copy], rows)
        self.assertEqual(rows, before)

    def test_different_voucher_match_blocks_archival(self):
        keep, copy, rows = self.fixture()
        rows["copy"][0]["suggested_voucher_id"] = "other-voucher"
        with self.assertRaisesRegex(ValueError, "Conflicting voucher"):
            validate(keep, [copy], rows)

    def test_different_transaction_blocks_archival(self):
        keep, copy, rows = self.fixture()
        rows["copy"][0]["debit"] = "21"
        with self.assertRaisesRegex(ValueError, "transactions differ"):
            validate(keep, [copy], rows)

    def test_completed_copy_cannot_be_archived(self):
        keep, copy, rows = self.fixture()
        copy["status"] = "completed"
        with self.assertRaisesRegex(ValueError, "CA review"):
            validate(keep, [copy], rows)

    def test_incomplete_keeper_cannot_replace_matched_copy(self):
        keep, copy, rows = self.fixture()
        rows["keep"][0]["is_matched"] = False
        with self.assertRaisesRegex(ValueError, "every line matched"):
            validate(keep, [copy], rows)

    def test_normalization_agrees_with_old_image_compatible_script(self):
        _, _, rows = self.fixture()
        row = rows["keep"][0]
        self.assertEqual(transaction_key(row), compatible_key(row))
        normalized = {**row, "debit": "20", "credit": 0, "description": "  PAYMENT  ", "reference": " pay1 "}
        self.assertEqual(transaction_key(row), transaction_key(normalized))
