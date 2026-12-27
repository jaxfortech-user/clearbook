"""Single-CA approval remains explicit, authorised, tenant-scoped and audited."""
import unittest
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.api.v1.vouchers import approve_voucher, VoucherApproveRequest


class VoucherApprovalTests(unittest.IsolatedAsyncioTestCase):
    def fixtures(self, maker='ca@example.test', role='ca_admin'):
        voucher=NS(id='voucher',tenant_id='firm',client_id='company',status='pending_approval',
            created_by=maker,voucher_date=date(2026,5,2),voucher_type='Payment',approved_by=None,party_name='Oasis Pipe & Fittings LLC',
            ledger_entries=[{'ledger_name':'Oasis Pipe & Fittings LLC','is_debit':True,'amount':4200,'bill_ref':'OP-APR-081'},
                            {'ledger_name':'Harbour Test Bank - MC-TEST-001','is_debit':False,'amount':4200}],
            approved_entries=None)
        client=NS(period_locked_until=None)
        db=NS(execute=AsyncMock(side_effect=[NS(scalar_one_or_none=lambda:voucher),NS(scalar_one_or_none=lambda:client)]),commit=AsyncMock())
        user=NS(id='ca-id',email='ca@example.test',tenant_id='firm',role=role)
        return voucher,client,db,user

    async def check_success(self,maker,mode):
        voucher,client,db,user=self.fixtures(maker)
        with patch('app.api.v1.vouchers.audit_log',AsyncMock()) as audit, \
             patch('app.api.v1.vouchers._check_bank_statement_match',AsyncMock(return_value=None)) as bank, \
             patch('app.api.v1.vouchers._check_credit_note_reference',AsyncMock(return_value=None)) as credit, \
             patch('app.services.bill_ledger.validate_settlement',AsyncMock()) as settlement:
            result=await approve_voucher(voucher.id,VoucherApproveRequest(approved_by='forged@example.test'),db,user)
        self.assertEqual(result['status'],'approved')
        self.assertEqual(voucher.approved_by,user.email)
        self.assertEqual(voucher.approved_entries,voucher.ledger_entries)
        settlement.assert_awaited_once_with(db,client,voucher)
        details=audit.await_args.kwargs['details']
        self.assertEqual(details['prepared_by'],maker)
        self.assertEqual(details['approved_by'],user.email)
        self.assertEqual(details['approval_mode'],mode)
        self.assertEqual(details['self_approved'],mode=='single_ca')
        self.assertEqual(audit.await_args.kwargs['tenant_id'],'firm')
        bank.assert_awaited_once_with(db,voucher)
        credit.assert_awaited_once_with(db,voucher)
        db.commit.assert_awaited_once()

    async def test_preparing_ca_can_approve_existing_pending_payment(self):
        await self.check_success('ca@example.test','single_ca')

    async def test_one_cent_or_missing_direction_blocks_approval(self):
        for field,value in (("amount",4200.01),("is_debit",None)):
            voucher,client,db,user=self.fixtures()
            voucher.ledger_entries[0][field]=value
            with patch("app.api.v1.vouchers._check_bank_statement_match",AsyncMock(return_value=None)), \
                 patch("app.api.v1.vouchers._check_credit_note_reference",AsyncMock(return_value=None)):
                with self.assertRaises(HTTPException) as error:
                    await approve_voucher(voucher.id,VoucherApproveRequest(),db,user)
            self.assertEqual(error.exception.status_code,400)
            db.commit.assert_not_awaited()

    async def test_same_ca_email_normalization_and_legacy_id_are_audited(self):
        for maker in (' CA@EXAMPLE.TEST ','ca-id'):
            await self.check_success(maker,'single_ca')

    async def test_independent_ca_can_still_approve(self):
        await self.check_success('staff@example.test','independent')

    async def test_staff_cannot_approve(self):
        voucher,_,db,user=self.fixtures(role='ca_staff')
        with self.assertRaises(HTTPException) as error:
            await approve_voucher(voucher.id,VoucherApproveRequest(),db,user)
        self.assertEqual(error.exception.status_code,403)
        self.assertIsNone(voucher.approved_by)
        db.commit.assert_not_awaited()

    async def test_same_ca_cannot_bypass_maker_period_tenant_or_status_checks(self):
        for issue in ('maker','period','tenant','status'):
            with self.subTest(issue=issue):
                voucher,client,db,user=self.fixtures()
                if issue=='maker':voucher.created_by=None
                if issue=='period':client.period_locked_until=date(2026,5,31)
                if issue=='tenant':voucher.tenant_id='another-firm'
                if issue=='status':voucher.status='draft'
                with self.assertRaises(HTTPException):
                    await approve_voucher(voucher.id,VoucherApproveRequest(),db,user)
                self.assertIsNone(voucher.approved_by)
                db.commit.assert_not_awaited()

    async def test_unbalanced_entries_remain_blocked_for_preparing_ca(self):
        voucher,_,db,user=self.fixtures()
        voucher.ledger_entries[1]['amount']=4000
        with patch('app.api.v1.vouchers._check_bank_statement_match',AsyncMock(return_value=None)), \
             patch('app.api.v1.vouchers._check_credit_note_reference',AsyncMock(return_value=None)):
            with self.assertRaises(HTTPException) as error:
                await approve_voucher(voucher.id,VoucherApproveRequest(),db,user)
        self.assertIn('do not balance',error.exception.detail)
        db.commit.assert_not_awaited()

    async def test_approval_cannot_also_post_to_tally(self):
        voucher,_,db,user=self.fixtures()
        with self.assertRaises(HTTPException) as error:
            await approve_voucher(voucher.id,VoucherApproveRequest(post_to_tally=True),db,user)
        self.assertEqual(error.exception.status_code,422)
        db.execute.assert_not_awaited()
