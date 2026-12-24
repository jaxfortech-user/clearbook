"""Bank workflow integration tests with isolated Tally, extraction and file storage."""
import io
import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, JSON
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from app.api.v1 import bank_reconciliation as bank
from app.models.audit_log import AuditLog
from app.models.tally_setup_job import TallySetupJob


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            from app.models.subscription import Subscription
            for model in (Subscription, bank.Client, bank.Document, AuditLog, bank.BankReconciliation, bank.BankTransaction,TallySetupJob):
                model.__table__.create(conn)
            with patch.object(bank.Voucher.__table__.c.line_items, "type", JSON()):
                bank.Voucher.__table__.create(conn)
        self.session = session = self.enterContext(Session(engine, expire_on_commit=False))

        async def execute(query, *args):
            if isinstance(query, TextClause):
                self.assertIn("pg_advisory_xact_lock", str(query))
                return
            return session.execute(query, *args)

        @asynccontextmanager
        async def nested():
            with session.begin_nested():
                yield

        self.db = NS(execute=execute, add=session.add, begin_nested=nested,
                     get=AsyncMock(side_effect=session.get), flush=AsyncMock(side_effect=session.flush),
                     commit=AsyncMock(side_effect=session.commit), refresh=AsyncMock(side_effect=session.refresh))
        self.user = NS(tenant_id="t", email="reviewer@example.com", role="ca_admin")
        session.add(bank.Client(id="c", name="Shop", tenant_id="t", tally_company="Shop"))
        session.commit()
        self.data = dict(document_number="RC-001", document_type="receipt", total_amount=10,
                         document_date="2026-08-02", buyer_name="Customer LLC", bank_account="Bank",
                         currency="AED", settles_invoice_number="SI-001")
        self.source("d")
        self.statement = dict(period_start="2026-08-01", period_end="2026-08-31",
                              opening_balance=100, closing_balance=110,
                              transactions=[dict(date="2026-08-02", description="RC-001 from Customer LLC",
                                                 credit=10, debit=0, balance=110)])
        self.enterContext(patch.object(bank, "extract_bank_statement", return_value=self.statement))
        for target, result in [
            ("company_setup.live_bank_accounts", ["Bank"]),
            ("documents._vendor_default_for", NS(expense_ledger="Fees", cost_centre=None)),
        ]:
            self.enterContext(patch("app.api.v1." + target, AsyncMock(return_value=result)))
        self.enterContext(patch("app.api.v1.documents._upload_to_s3"))
        self.book = self.enterContext(patch.object(bank, "read_book", AsyncMock(
            return_value=({"Opening": D(100), "Closing": D(100)}, []))))

    def source(self, identity):
        self.session.add(bank.Document(id=identity, tenant_id="t", client_id="c",
            file_name=identity+".pdf", status="extracted", declared_side="our_receipt_voucher",
            extracted_data=self.data))
        self.session.commit()

    async def upload(self):
        return await bank.upload_bank_statement(client_id="c", bank_ledger="Bank", db=self.db,
            current_user=self.user, file=UploadFile(filename="test.pdf", file=io.BytesIO(b"sample")))

    async def test_draft_retry_verified_readback_and_snapshot(self):
        result = await self.upload()
        self.assertEqual(result["summary"]["matched"], 0)
        self.assertEqual(self.session.query(bank.Voucher).count(), 1, result["workflow"])
        v = self.session.query(bank.Voucher).one()
        self.assertEqual((v.status, v.document_id), ("draft", "d"))
        rid = result["id"]
        with self.assertRaises(HTTPException) as error:
            await self.upload()
        self.assertEqual(error.exception.status_code, 409)
        retry = await bank.refresh_reconciliation_matches(self.db, rid, "t", self.user)
        self.assertEqual(retry["transactions"][0]["suggested_voucher_id"], v.id)
        self.assertEqual(self.session.query(bank.Voucher).count(), 1)
        complete = bank.ReconciliationPatch(status="completed")
        with self.assertRaises(HTTPException):
            await bank.patch_reconciliation(rid, complete, self.db, self.user)
        # Simulate the existing posting service returning a successful read-back.
        v.status, v.tally_verified_at = "synced_to_tally", datetime.now()
        v.tally_company, v.tally_verification = "Shop", {"tally_master_id": "101"}
        v.voucher_number, v.narration = "22", "Customer payment"
        self.session.commit()
        self.book.return_value = ({"Opening": D(100), "Closing": D(110)}, [
            (dict(date=v.voucher_date, type="Receipt", number="1", guid="g", master_id="101"), D(10))])
        updated = await bank.refresh_reconciliation_matches(self.db, rid, "t", self.user)
        self.assertEqual(updated["summary"]["matched"], 1)
        self.book.return_value[0]["Closing"] = D("110.01")
        with self.assertRaises(HTTPException):
            await bank.patch_reconciliation(rid, complete, self.db, self.user)
        self.book.return_value[0]["Closing"] = D(110)
        final = await bank.patch_reconciliation(rid, complete, self.db, self.user)
        self.assertEqual(final["final_brs"]["lines"][0]["tally_id"], "101")
        self.assertEqual(final["final_brs"]["bridge"]["variance"], 0)
        self.assertEqual(final["status"], "completed")

    async def test_ambiguous_evidence(self):
        self.source("d2")
        result = await self.upload()
        self.assertIn("Multiple", str(result["workflow"]))
        self.assertFalse(self.session.query(bank.Voucher).count())

    async def test_wrong_account_rolls_back_draft(self):
        self.session.get(bank.Document, "d").extracted_data = dict(self.data, bank_account="Other")
        self.session.commit()
        result = await self.upload()
        self.assertIn("direction", str(result["workflow"]))
        self.assertFalse(self.session.query(bank.Voucher).count())
        self.assertEqual(self.session.get(bank.Document, "d").status, "extracted")

    async def test_timeout_preserves_source_without_drafting(self):
        self.book.side_effect = TimeoutError()
        result = await self.upload()
        self.assertTrue(result["source_document_id"])
        self.assertTrue(result["workflow"]["error"])
        self.assertFalse(self.session.query(bank.Voucher).count())

    async def test_native_entry_blocks_duplicate(self):
        self.book.return_value = ({"Opening": D(100), "Closing": D(110)}, [
            (dict(type="Receipt", number="22", date="2026-08-02"), D(10))])
        result = await self.upload()
        self.assertTrue(result["workflow"]["issues"])
        self.assertFalse(self.session.query(bank.Voucher).count())

    async def test_bad_statement_arithmetic_does_not_read_or_draft(self):
        self.statement["closing_balance"] = 109
        result = await self.upload()
        self.assertIn("totals", result["workflow"]["error"])
        self.book.assert_not_awaited()
        self.assertFalse(self.session.query(bank.Voucher).count())

    async def test_duplicate_statement_reference_needs_review(self):
        self.statement["transactions"].append(dict(self.statement["transactions"][0], balance=120))
        self.statement["closing_balance"] = 120
        result = await self.upload()
        self.assertEqual(len(result["workflow"]["review"]), 2)
        self.assertFalse(self.session.query(bank.Voucher).count())

    async def test_prior_clearance_must_still_exist_in_live_books(self):
        from app.services.bank_workflow import check_prior_clearances
        prior = NS(voucher_date=datetime(2026, 7, 30).date(), tally_company="Shop",
                   voucher_type="Payment", tally_verification={}, tally_voucher_id="44",
                   approved_entries=[dict(ledger_name="Bank", is_debit=False, amount=231)])
        rec = NS(period_start=datetime(2026, 8, 1).date(), bank_account="Bank")
        with patch("app.services.bank_workflow.tally_report_vouchers", AsyncMock(return_value=[])) as read:
            with self.assertRaises(ValueError):
                await check_prior_clearances(NS(tally_company="Shop"), rec, [prior])
            read.return_value = [dict(date=prior.voucher_date, type="Payment", guid="g",
                master_id="44", entries=[dict(ledger_name="Bank", signed=D(-231))])]
            await check_prior_clearances(NS(tally_company="Shop"), rec, [prior])

    async def test_payment_fee_and_contra_are_separate_unposted_drafts(self):
        self.statement["transactions"] = []
        self.statement["closing_balance"] = 27.5
        for ref, side, value in [("PAY-001", "our_payment_voucher", 10),
                                 ("FEE-001", "bank_charges_voucher", 52.5),
                                 ("CONTRA-001", "contra_voucher", 10)]:
            data = dict(document_number=ref, total_amount=value, vendor_name="Supplier LLC",
                        document_date="2026-08-02", currency="AED", bank_account="Bank")
            if ref == "CONTRA-001":
                data["source_text"] = "Cash withdrawal from Bank to Cash."
            elif ref == "FEE-001":
                data.update(vat_amount=2.5, subtotal=50)
            else:
                data["settles_invoice_number"] = "PI-001"
            self.session.add(bank.Document(id=ref, tenant_id="t", client_id="c",
                file_name=ref+".pdf", status="reviewed", declared_side=side, extracted_data=data))
            self.statement["transactions"].append(dict(date="2026-08-02", reference=ref,
                                                        description=ref, credit=0, debit=value))
        self.session.commit()
        result = await self.upload()
        drafts = {v.document_id: v for v in self.session.query(bank.Voucher).all()}
        self.assertEqual(len(drafts), 3, result["workflow"])
        self.assertEqual(drafts["CONTRA-001"].voucher_type, "Contra")
        self.assertEqual(drafts["PAY-001"].bill_ref, "PI-001")
        self.assertEqual(drafts["FEE-001"].tax_amount, D("2.50"))
        self.assertTrue(all(v.status == "draft" and not v.tally_verified_at for v in drafts.values()))

    async def test_same_pdf_with_reparsed_references_cannot_create_second_statement(self):
        first = await self.upload()
        self.statement["transactions"][0].update(reference="RC-001", description="Customer LLC")
        with self.assertRaises(HTTPException) as exc:
            await self.upload()
        self.assertEqual(exc.exception.status_code, 409)
        self.assertIn(first["id"][:8], exc.exception.detail)
        self.assertEqual(self.session.query(bank.BankReconciliation).count(), 1)
        self.book.assert_awaited_once()
