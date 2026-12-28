import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from fastapi import HTTPException
from app.core.database import Base
from app.models.user import User
from app.models.tally_connector import TallyConnector
from app.models.tally_pairing import TallyPairing
from app.api.v1 import tally_pairing as pairing


class Adapter:
    def __init__(self, session):
        self.session = session
    async def execute(self, *a, **kw):
        return self.session.execute(*a, **kw)
    def add(self, obj):
        self.session.add(obj)
    async def flush(self):
        self.session.flush()
    async def commit(self):
        self.session.commit()


class PairingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        Base.metadata.create_all(self.engine, tables=[User.__table__, TallyConnector.__table__, TallyPairing.__table__])
        self.session = Session(self.engine, expire_on_commit=False)
        self.db = Adapter(self.session)
        self.admin = User(id='admin', tenant_id='firm', email='admin@example.com',
                          hashed_password='unused', role='ca_admin', is_active=True)
        self.session.add(self.admin)
        self.session.commit()
        self.request = SimpleNamespace(client=SimpleNamespace(host='127.0.0.1'))

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    async def test_existing_pc_cannot_be_linked_from_another_firm(self):
        self.session.add(TallyConnector(id='pc', tenant_id='other', name='Other PC',
                                       api_key='cb_test', status='connected'))
        self.session.commit()
        with patch.object(pairing.tunnel_manager, 'company_names') as names:
            with self.assertRaises(HTTPException) as exc:
                await pairing.connect_existing_company('pc',
                    pairing.PairCompany(client_id='client', tally_company='Workshop'), self.db, self.admin)
            self.assertEqual(exc.exception.status_code, 404)
            names.assert_not_called()

    async def test_assigned_pc_still_requires_company_identity_verification(self):
        self.session.add(TallyConnector(id='pc', tenant_id='firm', name='Office',
                                       api_key='cb_test', status='connected'))
        self.session.commit()
        root = SimpleNamespace(id='client', tenant_id='firm', name='Workshop', trade_name=None,
                               connector_id='pc', tally_company='Workshop', tally_setup={})
        catalog = dict(company_guid='guid', company='Workshop', synced_at='2026-05-01')
        with patch.object(pairing.tunnel_manager, 'is_connected', return_value=True), patch.object(
                pairing.tunnel_manager, 'tally_alive', return_value=True), patch.object(
                pairing.tunnel_manager, 'company_names', return_value=['Workshop']), patch(
                'app.api.v1.tally_workspaces.root_company', AsyncMock(return_value=root)), patch(
                'app.services.linked_tally.TallyGateway') as gateway, patch(
                'app.services.audit_service.log', AsyncMock()), patch(
                'app.services.master_workflow.schedule_discovery', AsyncMock()) as discover:
            gateway.return_value.inventory_masters = AsyncMock(return_value=catalog)
            result = await pairing.connect_existing_company('pc',
                pairing.PairCompany(client_id='client', tally_company='Workshop'), self.db, self.admin)
            gateway.return_value.inventory_masters.assert_awaited_once()
            discover.assert_awaited_once_with(self.db,'client','firm','admin')
            self.assertEqual(root.tally_setup['company_guid'], 'guid')
            self.assertTrue(result['connected'])

    async def test_existing_pc_connection_requires_administrator(self):
        with self.assertRaises(HTTPException) as exc:
            await pairing.connect_existing_company('pc',
                pairing.PairCompany(client_id='client', tally_company='Workshop'), self.db,
                SimpleNamespace(role='ca_staff', tenant_id='firm'))
        self.assertEqual(exc.exception.status_code, 403)

    async def test_one_time_code_and_tenant_scope(self):
        created = await pairing.create_pairing(pairing.PairName(name='Office'), self.db, self.admin)
        row = self.session.get(TallyPairing, created['id'])
        self.assertNotIn(created['code'], row.code_hash)
        with patch.object(pairing, 'throttle', AsyncMock()), patch.object(pairing, 'subscription', AsyncMock(return_value=None)):
            result = await pairing.redeem_pairing(pairing.PairCode(code=created['code']), self.request, self.db)
            self.assertTrue(result['api_key'].startswith('cb_'))
            self.assertEqual(self.session.get(TallyConnector, row.connector_id).tenant_id, 'firm')
            with self.assertRaises(HTTPException):
                await pairing.redeem_pairing(pairing.PairCode(code=created['code']), self.request, self.db)
        other = SimpleNamespace(role='ca_admin', tenant_id='other')
        with self.assertRaises(HTTPException):
            await pairing.pairing_status(created['id'], self.db, other)

    async def test_expired_revoked_and_staff_codes_rejected(self):
        with self.assertRaises(HTTPException):
            await pairing.create_pairing(pairing.PairName(name='PC'), self.db,
                SimpleNamespace(role='ca_staff', tenant_id='firm'))
        for revoked in (False, True):
            created = await pairing.create_pairing(pairing.PairName(name='PC'), self.db, self.admin)
            row = self.session.get(TallyPairing, created['id'])
            if revoked:
                await pairing.revoke_pairing(row.id, self.db, self.admin)
            else:
                row.expires_at = datetime.utcnow()-timedelta(seconds=1)
                self.session.commit()
            with patch.object(pairing, 'throttle', AsyncMock()):
                with self.assertRaises(HTTPException):
                    await pairing.redeem_pairing(pairing.PairCode(code=created['code']), self.request, self.db)
        self.assertEqual(len(self.session.execute(select(TallyConnector)).scalars().all()), 0)
