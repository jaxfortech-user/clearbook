"""Exercise statement upload with real foreign keys and isolated external services."""
import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import UploadFile
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from app.api.v1 import bank_reconciliation as bank
from app.models.audit_log import AuditLog


class StatementUploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_statement_retains_document_before_reconciliation(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.exec_driver_sql("CREATE TABLE clients (id TEXT PRIMARY KEY)")
            conn.exec_driver_sql("INSERT INTO clients VALUES ('client')")
            from app.models.subscription import Subscription
            for model in (Subscription, bank.Document, AuditLog, bank.BankReconciliation, bank.BankTransaction):
                model.__table__.create(conn)
        session = self.enterContext(Session(engine, expire_on_commit=False))
        client = SimpleNamespace(id="client", period_locked_until=None)

        async def execute(query, *args):
            if isinstance(query, TextClause):
                self.assertIn("pg_advisory_xact_lock", str(query))
                return
            if query.column_descriptions[0]["entity"] is bank.Client:
                return SimpleNamespace(scalar_one_or_none=lambda: client)
            return session.execute(query)

        db = SimpleNamespace(add=session.add, execute=execute,
                             flush=AsyncMock(side_effect=session.flush),
                             commit=AsyncMock(side_effect=session.commit),
                             refresh=AsyncMock(side_effect=session.refresh))
        parsed = dict(period_start="2026-08-01", period_end="2026-08-31",
                      opening_balance=100, closing_balance=90,
                      transactions=[dict(date="2026-08-02", description="Fee",
                                         debit=10, credit=0, balance=90)])
        self.enterContext(patch.object(bank, "extract_bank_statement", return_value=parsed))
        self.enterContext(patch("app.api.v1.company_setup.live_bank_accounts", AsyncMock(return_value=["Bank"])))
        self.enterContext(patch("app.api.v1.documents._upload_to_s3"))
        for name in ("_run_bank_workflow", "_rec_out"):
            self.enterContext(patch.object(bank, name, AsyncMock(return_value={})))
        await bank.upload_bank_statement(
            client_id="client", bank_ledger="Bank", db=db,
            current_user=SimpleNamespace(tenant_id="tenant", email="test@example.com"),
            file=UploadFile(filename="August.pdf", file=io.BytesIO(b"test statement")))
        db.commit.assert_awaited_once()
        rec = session.query(bank.BankReconciliation).one()
        self.assertEqual(rec.source_document_id, session.query(bank.Document).one().id)
        self.assertEqual(rec.period_start.isoformat(), "2026-08-01")
        self.assertEqual(session.query(bank.BankTransaction).one().reconciliation_id, rec.id)
