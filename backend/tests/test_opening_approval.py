"""Single-CA approval retains role controls and records the approval identity."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.api.v1.opening_balances import approve_opening


class OpeningApprovalTests(unittest.IsolatedAsyncioTestCase):
    def fixtures(self, preparer="ca@example.test", role="ca_admin"):
        client=NS(id="company",tenant_id="firm")
        job=NS(id="plan",payload={"kind":"company_opening","prepared_by":preparer,"source_document_ids":["source"]})
        doc=NS(status="extracted", content_hash="digest", extracted_data={}, corrections={}, shared_source_hash=None)
        db=NS(execute=AsyncMock(),commit=AsyncMock())
        db.execute.side_effect=[NS(scalar_one_or_none=lambda:job),NS(scalar_one_or_none=lambda:doc),
                                NS(scalar_one_or_none=lambda:job)]
        user=NS(id="ca",email="ca@example.test",role=role)
        return client,job,db,user

    async def test_preparing_ca_can_approve_existing_plan_with_explicit_audit(self):
        client,job,db,user=self.fixtures()
        with patch("app.api.v1.opening_balances.scoped_client",AsyncMock(return_value=client)), \
             patch("app.api.v1.opening_balances.audit_log",AsyncMock()) as audit, \
             patch("app.api.v1.opening_balances.execute",AsyncMock(return_value={"state":"verified"})) as execute:
            result=await approve_opening(client.id,job.id,db,user)
        self.assertEqual(result["state"],"verified")
        self.assertEqual(len(job.payload["opening_evidence"]["source"]),64)
        self.assertEqual(job.payload["approved_by"],user.email)
        self.assertEqual(job.payload["approval_mode"],"single_ca")
        self.assertTrue(audit.await_args.kwargs["details"]["self_approved"])
        execute.assert_awaited_once_with(db,client,job,user.email)
        db.commit.assert_awaited_once()

    async def test_another_ca_can_approve_and_retry_preserves_first_approval(self):
        client,job,db,user=self.fixtures(preparer="staff@example.test")
        with patch("app.api.v1.opening_balances.scoped_client",AsyncMock(return_value=client)), \
             patch("app.api.v1.opening_balances.audit_log",AsyncMock()) as audit, \
             patch("app.api.v1.opening_balances.execute",AsyncMock(return_value={"state":"verified"})):
            await approve_opening(client.id,job.id,db,user)
            await approve_opening(client.id,job.id,db,NS(email="another@example.test",role="ca_admin"))
        self.assertEqual(job.payload["approved_by"],"ca@example.test")
        self.assertEqual(job.payload["approval_mode"],"independent")
        self.assertFalse(job.payload["self_approved"])
        audit.assert_awaited_once()

    async def test_missing_source_does_not_authorize_a_write(self):
        client,job,db,user=self.fixtures()
        job.payload.pop("source_document_ids")
        with patch("app.api.v1.opening_balances.scoped_client",AsyncMock(return_value=client)), \
             patch("app.api.v1.opening_balances.execute",AsyncMock()) as execute:
            with self.assertRaises(HTTPException):
                await approve_opening(client.id,job.id,db,user)
            execute.assert_not_awaited()
            db.commit.assert_not_awaited()

    async def test_staff_cannot_approve_their_own_plan(self):
        client,job,db,user=self.fixtures(role="ca_staff")
        with patch("app.api.v1.opening_balances.scoped_client",AsyncMock(return_value=client)), \
             patch("app.api.v1.opening_balances.execute",AsyncMock()) as execute:
            with self.assertRaises(HTTPException) as error:
                await approve_opening(client.id,job.id,db,user)
        self.assertEqual(error.exception.status_code,403)
        self.assertNotIn("approved_by",job.payload)
        db.execute.assert_not_awaited()
        execute.assert_not_awaited()
