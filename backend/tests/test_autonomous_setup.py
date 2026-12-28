import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.services.autonomous_setup import eligible, enforce_policy, assert_authority, chart_csv, valid_grant, run_automatic


class AutonomyTests(unittest.IsolatedAsyncioTestCase):
    def row(self,**changes):
        return dict(dict(name="Courier Charges",group="Indirect Expenses",selected=True,action="Create",
                         source="invoice",sources=["a.pdf"],source_count=1,evidence_score=95,
                         review_reasons=[]),**changes)

    def test_evidence_and_groups(self):
        self.assertTrue(eligible(self.row(),{}))
        for change in ({"selected":False},{"evidence_score":60},{"source_count":0},
                       {"review_reasons":["Conflict"]},{"group":"Bank Accounts"},
                       {"source":"Starter suggestion"},{"group":"Fixed Assets"}):
            self.assertFalse(eligible(self.row(**change),{}))

    def test_vat_requires_approved_matching_rate(self):
        row=self.row(name="Input VAT 5%",group="Duties & Taxes")
        self.assertFalse(eligible(row,{}))
        self.assertFalse(eligible(row,{"tax_registered":True,"vat_rate":10}))
        self.assertTrue(eligible(row,{"tax_registered":True,"vat_rate":5}))

    def test_policy_conflicts(self):
        policy={"currency":"AED","tax_registered":False,"inventory_tracking":True}
        enforce_policy(policy,{"currency":"AED","vat_amount":0})
        for data in ({"currency":"USD"},{"vat_amount":5}):
            with self.assertRaises(HTTPException):
                enforce_policy(policy,data)
        with self.assertRaises(HTTPException):
            enforce_policy({"vat_rate":5},{"vat_rate":10})

    def test_asset_policy(self):
        with self.assertRaises(HTTPException):
            enforce_policy({"capitalization_threshold":1000},
                {"line_items":[{"amount":1200}]},NS(asset_treatment="expense"))

    def test_reviewed_fx_only(self):
        terms=NS(source_currency="USD",rate_evidence="Reviewed rate",rate_date="2026-01-01",aed_per_unit=4)
        enforce_policy({"currency":"AED"},{"currency":"USD"},terms)
        with self.assertRaises(HTTPException):
            enforce_policy({"currency":"AED"},{"currency":"USD"},None)

    async def test_grant_expiry_and_policy_revision(self):
        client=NS(tenant_id="t",id="c",tally_setup={"company_guid":"g"})
        grant=NS(id="a",active=True,expires_at=datetime.utcnow()+timedelta(days=1),revision=2,policy_revision=3)
        db=NS(execute=AsyncMock(return_value=NS(scalar_one_or_none=lambda:grant)))
        with patch("app.services.autonomous_setup.policy_for",AsyncMock(return_value=NS(revision=3))):
            self.assertIs(await valid_grant(db,client,"a",2),grant)
            self.assertIsNone(await valid_grant(db,client,"a",1))
            grant.expires_at=datetime.utcnow()-timedelta(seconds=1)
            self.assertIsNone(await valid_grant(db,client))
        grant.expires_at=datetime.utcnow()+timedelta(days=1)
        with patch("app.services.autonomous_setup.policy_for",AsyncMock(return_value=NS(revision=4))):
            self.assertIsNone(await valid_grant(db,client))

    async def test_revoked_or_different_owner_cannot_execute(self):
        client=NS(tenant_id="t")
        user=NS(id="u",tenant_id="t",is_active=True,role="ca_admin")
        with patch("app.services.autonomous_setup.valid_grant",AsyncMock(return_value=None)):
            with self.assertRaises(HTTPException):
                await assert_authority(None,client,user,{"id":"g","revision":1})
        grant=NS(actor_id="other")
        with patch("app.services.autonomous_setup.valid_grant",AsyncMock(return_value=grant)):
            with self.assertRaises(HTTPException):
                await assert_authority(None,client,user,{"id":"g","revision":1})

    def test_csv_zero_openings(self):
        from app.services.ledger_import import parse_chart
        rows=parse_chart(chart_csv([self.row()]))
        self.assertEqual(rows[0]["name"],"Courier Charges")
