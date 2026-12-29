"""Background reads must not make prepared entries stale. Real company changes must."""
import copy
import unittest
from datetime import date, datetime

from sqlalchemy import create_engine, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from app.models.client import Client

THEN = datetime(2026, 5, 1)


@compiles(JSONB, "sqlite")
def sqlite_jsonb(element, compiler, **kwargs):
    return "JSON"


def setup(**catalog):
    return dict(company_guid="g", company="Company", checked_at="1", status="needs_review", catalog={**dict(
        synced_at="1", ledger_names=["Cash", "Rent"], ledger_groups={"cash": "Cash-in-Hand", "rent": "Indirect Expenses"},
        stock_items=[dict(name="Oil", unit="L")], units=["L"], godowns=["Main Location"]), **catalog})


class CompanyTimestamp(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Client.__table__.create(engine)
        self.db = Session(engine)
        self.client = Client(id="c", tenant_id="t", name="Company", tally_company="Company", tally_setup=setup(), updated_at=THEN)
        self.db.add(self.client)
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def after(self, **changes):
        self.client.tally_setup = setup()
        self.client.updated_at = THEN
        self.db.commit()
        for key, value in changes.items():
            setattr(self.client, key, value)
        self.db.commit()
        self.db.expire_all()
        for key, value in changes.items():
            self.assertEqual(getattr(self.client, key), value)
        return self.client.updated_at

    def test_background_reads_keep_the_timestamp(self):
        more = setup(synced_at="2", ledger_names=["Cash", "Rent", "Owner Capital"], ledger_groups={
            "cash": "Cash-in-Hand", "rent": "Indirect Expenses", "owner capital": "Capital Account"})
        for changes in (dict(tally_last_sync=datetime(2026, 5, 2)), dict(tally_connector_status="disconnected"),
                        dict(tally_setup={**setup(synced_at="2"), "checked_at": "2", "refresh_requested": "2"}),
                        dict(tally_setup=more, tally_last_sync=datetime(2026, 5, 3))):
            with self.subTest(sorted(changes)):
                self.assertEqual(self.after(**changes), THEN)

    def test_real_changes_move_the_timestamp(self):
        removed = setup(ledger_names=["Cash"], ledger_groups={"cash": "Cash-in-Hand"})
        regrouped = setup(ledger_groups={"cash": "Cash-in-Hand", "rent": "Direct Expenses"})
        unit = setup(stock_items=[dict(name="Oil", unit="Pcs")])
        self.client.tally_setup = setup(policy_facts={"vat_rate": 5})
        self.client.updated_at = THEN
        self.db.commit()
        self.client.tally_setup = setup(policy_facts={"vat_rate": 0})
        self.db.commit()
        self.assertGreater(self.client.updated_at, THEN)
        for changes in (dict(tally_setup=removed), dict(tally_setup=regrouped), dict(tally_setup=unit),
                        dict(tally_setup={**setup(), "company_guid": "other"}), dict(tally_setup={}),
                        dict(tally_setup={**setup(), "vat_configuration": {"rate": 5}}),
                        dict(tally_connector_status="connected", trn="100000000000001"),
                        dict(period_locked_until=date(2026, 5, 31)), dict(tally_inventory_mappings={"g": {}}),
                        dict(connector_id="pc-2")):
            with self.subTest(sorted(changes)):
                self.assertGreater(self.after(**copy.deepcopy(changes)), THEN)

    def test_connector_status_statement_keeps_the_timestamp(self):
        import inspect as source
        from app.api.v1.tally_ws import _set_connector_status
        self.assertIn("updated_at=Client.updated_at", source.getsource(_set_connector_status))
        self.db.execute(update(Client).where(Client.id == "c").values(tally_connector_status="connected",
                                                                     updated_at=Client.updated_at))
        self.db.commit()
        self.db.expire_all()
        self.assertEqual(self.client.updated_at, THEN)
