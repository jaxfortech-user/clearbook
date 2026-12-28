from collections import Counter
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from xml.etree.ElementTree import fromstring

from fastapi import HTTPException
from app.services.master_catalog import attach_chart, build_setup, health, read_chart
from app.services.decision_jobs import refresh_due
from app.services.decision_engine import graph, readiness
from app.services.resolution_actions import review_actions, consolidate


def example():
    company = NS(id="b",tenant_id="t",connector_id="pc",tally_company="The Studio",
                 trn=None,tally_setup={"company":"The Studio","company_guid":"guid"})
    catalog = dict(company="The Studio",company_guid="guid",synced_at=datetime.now(timezone.utc).isoformat(),
                   stock_items=[],stock_groups=["Primary"],godowns=["Room"],units=[],unit_precision={})
    return company, catalog


def chart():
    return {"cash":fromstring('<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>'),
            "office rent":fromstring('<LEDGER NAME="Office Rent"><PARENT>Indirect Expenses</PARENT></LEDGER>')}


class MasterCoverage(IsolatedAsyncioTestCase):
    def test_invalid_units_are_not_treated_as_empty(self):
        client, catalog = example()
        attach_chart(catalog, chart())
        client.tally_setup = build_setup(client, dict(catalog, units=1))
        self.assertEqual(health(client)["missing"], ["units"])
        self.assertFalse(health(client)["complete"])

    def test_recent_inventory_only_is_not_a_chart(self):
        client, catalog = example()
        client.tally_setup = build_setup(client,catalog)
        self.assertTrue(refresh_due(client,datetime.now(timezone.utc)))
        self.assertEqual(health(client)["missing"],["ledger_names"])
        self.assertEqual(health(client)["inventory"],"empty")
        self.assertNotIn("ledger_names",health(client)["counts"])

    def test_independent_ages_identity_and_empty_collections(self):
        client,catalog = example()
        attach_chart(catalog,chart())
        client.tally_setup = build_setup(client,catalog)
        self.assertTrue(health(client)["complete"])
        self.assertEqual(catalog["ledger_names"],["Cash","Office Rent"])
        self.assertEqual(catalog["ledger_groups"]["office rent"], "Indirect Expenses")
        client.tally_setup["catalog"]["section_times"]["units"]="2020-01-01"
        self.assertEqual(health(client)["stale"],["units"])
        self.assertEqual(health(client)["counts"]["stock_items"],0)
        client.connector_id="different"
        self.assertFalse(health(client)["bound"])
        self.assertEqual(health(client)["counts"],{})

    async def test_incomplete_read_retains_only_scoped_prior_evidence(self):
        client,catalog = example()
        attach_chart(catalog,chart())
        client.tally_setup=build_setup(client,catalog)
        _,partial=example()
        with patch("app.services.ledger_import.live",AsyncMock(side_effect=ConnectionError())):
            await read_chart(client,partial,optional=True)
            with self.assertRaises(ConnectionError):
                await read_chart(client,partial)
        saved=build_setup(client,partial)["catalog"]
        self.assertNotIn("ledger_names",saved)
        self.assertEqual(saved["last_verified"]["ledger_names"]["values"],["Cash","Office Rent"])
        client.connector_id="other"
        self.assertNotIn("last_verified",build_setup(client,partial)["catalog"])
        with self.assertRaises(HTTPException):
            build_setup(client,dict(partial,company_guid="wrong"))

    def test_time_only_refresh_is_not_a_new_decision(self):
        client,catalog=example()
        attach_chart(catalog,chart())
        doc=NS(id="d",tenant_id="t",client_id="b",status="extracted",extracted_data={})
        def version():
            snap=build_setup(client,catalog)["catalog"]
            return graph(client,[doc],{}, {},[],set(),{},snap)["d"]["version"]
        before=version()
        catalog["synced_at"]=(datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat()
        self.assertEqual(before,version())
        catalog["ledger_groups"]["office rent"]="Direct Expenses"
        self.assertNotEqual(before,version())

    def test_unknown_chart_consolidates_but_blocks_each_review(self):
        docs={k:NS(document_type="purchase_invoice",status="voucher_created",extracted_data={}) for k in "ab"}
        active={k:NS(document_id=k,id=k,stock_items=[],status="draft") for k in docs}
        reviews=[NS(document_id=k,state="needs_attention",updated_at=datetime.now(),
                 issues=[dict(message=f"Ledger '{k}' is missing. Review its company master setup")]) for k in docs]
        flags=[]
        def flag(area,code,ids,message,fields):
            flags.append(dict(area=area,code=code,documents=[dict(id=i) for i in ids],message=message,
                              fields=fields,voucher=None,severity="review"))
        review_actions(reviews,docs,active,flag,Counter(),{"_ledger_state":"unavailable"})
        rows=consolidate(flags)
        self.assertEqual([(r["code"],r["occurrences"]) for r in rows],[("ledger_unavailable",2)])
        nodes={k:dict(holds=[]) for k in docs}
        readiness(nodes,flags,active,reviews,dict(complete=False,fresh=[]),Counter(),set())
        for n in nodes.values():
            self.assertEqual(n["master_holds"],["ledger_unavailable"])
            self.assertEqual(n["readiness"],"master_review")
