import unittest
from contextlib import asynccontextmanager, redirect_stdout
from datetime import date, datetime
from io import StringIO
from types import SimpleNamespace as NS
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.database import Base
from app.models.accounting_work import AccountingJob, AccountingReview
from app.models.audit_log import AuditLog
from app.models.client import Client
from app.models.document import Document
from app.models.user import User
from app.models.voucher import Voucher
from scripts import reprocess_companies as batch
from tests.test_accounting_review_queue import Adapter


class ReprocessCompaniesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine, expire_on_commit=False)
        self.db = Adapter(self.session)
        self.actor = User(id="admin", tenant_id="firm", email="admin@example.test", hashed_password="unused", role="ca_admin", is_active=True)
        self.session.add(self.actor)
        for id, tenant in (("a", "firm"), ("b", "firm"), ("other", "outside")):
            self.session.add(Client(id=id, tenant_id=tenant, name=id, is_active=True))
            self.session.add(Document(id=id, tenant_id=tenant, client_id=id, file_name=id + ".pdf",
                s3_key="stored/" + id, status="needs_review", extracted_data={"source_text": "Saved source"}))
        self.session.commit()
        @asynccontextmanager
        async def factory():
            yield self.db
        @asynccontextmanager
        async def begin():
            with self.session.begin_nested():
                yield
        self.db.begin = begin
        self.enterContext(patch.object(batch, "AsyncSessionLocal", factory))

    async def asyncTearDown(self):
        self.session.close()
        self.engine.dispose()

    async def run_batch(self, **changes):
        args = dict(actor=self.actor.email, batch="release-one", client_id=None, apply=False, status=False, retry_extraction=False)
        args.update(changes)
        with redirect_stdout(StringIO()):
            return await batch.run(NS(**args))

    def voucher(self, status="draft", **changes):
        values = dict(id="voucher", tenant_id="firm", client_id="a", document_id="a", voucher_type="Sales",
            voucher_date=date(2026, 5, 1), amount=100, status=status)
        values.update(changes)
        v = Voucher(**values)
        self.session.add(v)
        self.session.add(AuditLog(entity_type="voucher", entity_id=v.id, client_id="a", tenant_id="firm",
                                  action="created_from_document"))
        self.session.commit()
        return v

    async def test_client_filter_scopes_jobs_and_rejects_outside_company(self):
        with self.assertRaises(ValueError):
            await self.run_batch(client_id="other", apply=True)
        for mode in ({}, {"apply": True}, {"status": True}):
            rows = await self.run_batch(client_id="a", **mode)
            self.assertEqual([r["client_id"] for r in rows], ["a"])
        self.assertEqual({job.client_id for job in self.session.query(AccountingJob)}, {"a"})

    async def test_preview_is_read_only_and_excludes_other_firms(self):
        results = await self.run_batch()
        self.assertEqual({r["client_id"] for r in results}, {"a", "b"})
        self.assertEqual(sum(r["would_queue"]["prepare"] for r in results), 2)
        self.assertEqual(self.session.query(AccountingJob).count(), 0)
        self.assertEqual(self.session.query(AuditLog).count(), 0)

    async def test_apply_is_idempotent_without_source_changes_approval_or_posting(self):
        source = self.session.get(Document, "a")
        original = dict(source.extracted_data)
        await self.run_batch(apply=True)
        ids = {j.id for j in self.session.query(AccountingJob)}
        self.assertEqual(len(ids), 4)
        await self.run_batch(apply=True)
        self.assertEqual(ids, {j.id for j in self.session.query(AccountingJob)})
        self.assertEqual(source.extracted_data, original)
        self.assertEqual({j.action for j in self.session.query(AccountingJob)}, {"prepare", "master_discovery"})
        self.assertEqual(self.session.query(Voucher).count(), 0)
        results = await self.run_batch(status=True)
        self.assertEqual(sum(sum(r["jobs"].values()) for r in results), 2)

    async def test_protected_and_reviewed_accounting_is_skipped(self):
        v = self.voucher(status="approved", approved_at=datetime.utcnow())
        result = await self.run_batch()
        self.assertEqual(result[0]["skipped"], {"protected_voucher": 1})
        v.status = "draft"; v.approved_at = None
        self.session.add(AccountingReview(document_id="a", tenant_id="firm", client_id="a", reviewed_by="reviewer"))
        self.session.commit()
        result = await self.run_batch()
        self.assertEqual(result[0]["skipped"], {"reviewed_accounting": 1})

    async def test_manual_edits_are_not_reprocessed(self):
        self.voucher()
        self.session.add(AuditLog(entity_type="voucher", entity_id="voucher", client_id="a", tenant_id="firm", action="entries_updated"))
        self.session.commit()
        result = await self.run_batch()
        self.assertEqual(result[0]["skipped"], {"manual_or_edited_draft": 1})

    async def test_missing_source_requires_opt_in_and_uses_existing_file(self):
        doc = self.session.get(Document, "a")
        doc.extracted_data = {}; doc.status = "uploaded"
        self.session.commit()
        preview = await self.run_batch()
        self.assertEqual(preview[0]["skipped"], {"source_recovery_required": 1})
        self.assertEqual(preview[0]["source_recovery"][0]["file"], "a.pdf")
        result = await self.run_batch(apply=True, retry_extraction=True)
        self.assertEqual(result[0]["queued"], {"extract": 1})
        self.assertEqual(self.session.get(Document, "a").s3_key, "stored/a")

    async def test_extraction_never_overwrites_a_voucher_correction_or_bank_statement(self):
        doc = self.session.get(Document, "a"); doc.extracted_data = {}
        self.voucher()
        for data, corrections in (({}, {"invoice_date": "2026-05-01"}), ({"document_type": "bank_statement"}, {})):
            doc.extracted_data = data; doc.corrections = corrections
            self.session.commit()
            result = await self.run_batch(retry_extraction=True)
            self.assertFalse(result[0]["would_queue"])

    async def test_active_approved_work_skips_only_its_company(self):
        self.session.add(AccountingJob(tenant_id="firm", client_id="a", actor_id="admin", action="post",
            target_id="voucher", request_key="posting", state="running"))
        self.session.commit()
        result = await self.run_batch(apply=True)
        self.assertEqual(result[0]["skipped_company"], "approved_work_in_progress")
        self.assertEqual(result[1]["queued"], {"prepare": 1})
        self.assertFalse(self.session.query(AccountingJob).filter_by(client_id="a", action="prepare").count())

    async def test_staff_or_inactive_accounts_cannot_reprocess(self):
        for attr, value in (("role", "ca_staff"), ("is_active", False)):
            old = getattr(self.actor, attr); setattr(self.actor, attr, value); self.session.commit()
            with self.assertRaises(ValueError):
                await self.run_batch(apply=True)
            setattr(self.actor, attr, old); self.session.commit()
        self.assertEqual(self.session.query(AccountingJob).count(), 0)
