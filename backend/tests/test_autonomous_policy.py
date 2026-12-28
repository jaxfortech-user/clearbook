import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from app.services.autonomous_policy import tally_facts, suggestions, conflicts, check_live_policy
from app.services.autonomous_setup import authorized, eligible, eligible_party


class PolicyEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def test_explicit_company_fields_only(self):
        company=ET.fromstring('<COMPANY><BASECURRENCYNAME>AED</BASECURRENCYNAME><ISTRACKINGON>No</ISTRACKINGON><OTHER><BASECURRENCYNAME>USD</BASECURRENCYNAME></OTHER></COMPANY>')
        self.assertEqual(tally_facts(company),{"currency":"AED","inventory_tracking":False})
        self.assertEqual(tally_facts(ET.fromstring('<COMPANY><BASECURRENCYNAME>د.إ</BASECURRENCYNAME></COMPANY>')), {})
        self.assertEqual(tally_facts(ET.fromstring('<COMPANY><ISTRACKINGON>Yes</ISTRACKINGON><ISTRACKINGON>No</ISTRACKINGON></COMPANY>')), {})

    def test_suggestions_require_bound_fresh_snapshot(self):
        now=datetime.now(timezone.utc)
        catalog=dict(company_guid="g",company="Example",connector_id="p",synced_at=now.isoformat(),
                     policy_facts={"currency":"AED","inventory_tracking":True})
        client=NS(tally_company="Example",connector_id="p",tally_setup={"company_guid":"g","catalog":catalog})
        self.assertEqual(suggestions(client,now)["currency"],"AED")
        self.assertEqual(suggestions(client,now+timedelta(hours=7)),{})
        client.connector_id="other"
        self.assertEqual(suggestions(client,now),{})

    def test_group_grants_still_require_evidence(self):
        row=dict(name="Rent",group="Indirect Expenses",selected=True,action="Create",source="invoice",
                 sources=["a"],source_count=1,evidence_score=95,review_reasons=[])
        grants=[{"group":"Indirect Expenses","future":True}]
        self.assertTrue(authorized(row,grants) and eligible(row,{}))
        self.assertFalse(authorized(dict(row,group="Bank Accounts"),grants))
        self.assertFalse(eligible(dict(row,evidence_score=50),{}))
        self.assertFalse(authorized(dict(row,name="Other"),[{"name":"Rent","group":"Indirect Expenses"}]))

    async def test_live_conflict_and_identity_block_writes(self):
        client=NS(tally_company="Example",tally_setup={"company_guid":"g"})
        company=ET.fromstring('<COMPANY><GUID>g</GUID><BASECURRENCYNAME>USD</BASECURRENCYNAME></COMPANY>')
        with patch("app.services.linked_tally.TallyGateway.object",AsyncMock(return_value=company)):
            with self.assertRaises(HTTPException):
                await check_live_policy(client,{"currency":"AED"})
            await check_live_policy(client,{"currency":"USD"})
            client.tally_setup["company_guid"]="other"
            with self.assertRaises(HTTPException):
                await check_live_policy(client,{})

    def test_unknown_facts_do_not_conflict(self):
        self.assertEqual(conflicts({"currency":"AED"},{}),[])

    def test_party_requires_role_identity_and_explicit_grant(self):
        row=dict(data=dict(name="Example",kind="supplier",trn="123456789012345",address="Office 1",
                           city="Dubai",country="UAE"),selected=True,existing=False,conflict=False,
                 missing=[],review_reasons=[],source_count=1,evidence_score=95,confidence=95,
                 evidence=[dict(field=f,text="printed",confidence=95) for f in ("vendor_name","vendor_trn")])
        grants=[dict(party_kind="supplier",future=True)]
        self.assertTrue(eligible_party(row,grants))
        self.assertFalse(eligible_party(row,[]))
        self.assertFalse(eligible_party(dict(row,conflict=True),grants))
        self.assertFalse(eligible_party(dict(row,evidence=[]),grants))
