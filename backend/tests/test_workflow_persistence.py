"""Real ORM persistence/tenant tests using isolated SQLite, not production data.

PostgreSQL advisory locks and migrations are covered separately; SQLite does not
claim to exercise their concurrency semantics.
"""
import unittest
from datetime import date
from types import SimpleNamespace
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import JSONB
from httpx import AsyncClient, ASGITransport
from app.core.database import Base, get_db
from app.core.deps import get_current_user
from app.models.client import Client
from app.models.client_period import ClientPeriod, PeriodChecklistItem, ChecklistPhase, ChecklistStatus, PeriodStatus
from app.main import app


@compiles(JSONB, "sqlite")
def sqlite_jsonb(element, compiler, **kwargs):
    return "JSON"


class DatabaseAdapter:
    def __init__(self, session): self.session=session
    async def execute(self, query, *args, **kwargs): return self.session.execute(query,*args,**kwargs)
    async def commit(self): self.session.commit()
    async def rollback(self): self.session.rollback()
    async def flush(self): self.session.flush()
    async def refresh(self, item): self.session.refresh(item)
    def add(self, item): self.session.add(item)


class ChecklistPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine=create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.session=Session(self.engine,expire_on_commit=False)
        self.actor=SimpleNamespace(id='10000000-0000-0000-0000-000000000001',tenant_id='firm-a',role='ca_admin',email='reviewer@example.test')
        self.client_a='20000000-0000-0000-0000-000000000001'
        self.client_b='20000000-0000-0000-0000-000000000002'
        self.client_other='20000000-0000-0000-0000-000000000003'
        self.period_a='30000000-0000-0000-0000-000000000001'
        self.period_b='30000000-0000-0000-0000-000000000002'
        for cid,tenant in ((self.client_a,'firm-a'),(self.client_b,'firm-a'),(self.client_other,'firm-b')):
            self.session.add(Client(id=cid,tenant_id=tenant,name='Test '+cid,tally_setup={}))
        for pid,cid in ((self.period_a,self.client_a),(self.period_b,self.client_b)):
            period=ClientPeriod(id=pid,tenant_id='firm-a',client_id=cid,period_start=date(2026,5,1),period_end=date(2026,5,31),status=PeriodStatus.OPEN)
            period.checklist_items=[PeriodChecklistItem(id=pid.replace('300','400',1),tenant_id='firm-a',step_number=1,
                item_key='trial_balance',phase=ChecklistPhase.CLOSE_AND_VERIFY,title='Review trial balance',status=ChecklistStatus.PENDING)]
            self.session.add(period)
        self.session.commit()
        adapter=DatabaseAdapter(self.session)
        async def database():
            try: yield adapter
            except Exception:
                self.session.rollback()
                raise
        app.dependency_overrides[get_db]=database
        app.dependency_overrides[get_current_user]=lambda:self.actor
        self.http=AsyncClient(transport=ASGITransport(app=app),base_url='http://test')

    async def asyncTearDown(self):
        await self.http.aclose()
        app.dependency_overrides.pop(get_db,None)
        app.dependency_overrides.pop(get_current_user,None)
        self.session.close()
        self.engine.dispose()

    async def test_both_screens_read_and_update_the_same_persisted_item(self):
        global_view=await self.http.get(f'/api/v1/checklist/{self.client_a}?period=2026-05')
        self.assertEqual(global_view.status_code,200,global_view.text)
        item=global_view.json()['items'][0]
        response=await self.http.put(f'/api/v1/checklist/{self.client_a}/{item["id"]}?period=2026-05',json={'status':'complete'})
        self.assertEqual(response.status_code,200,response.text)
        period_view=await self.http.get(f'/api/v1/periods/{self.period_a}')
        saved=period_view.json()['checklist'][0]
        self.assertEqual(saved['id'],item['id'])
        self.assertEqual(saved['status'],'COMPLETE')
        self.assertEqual(saved['completed_by'],self.actor.id)

    async def test_cross_tenant_and_cross_client_item_access_is_denied(self):
        foreign=await self.http.get(f'/api/v1/checklist/{self.client_other}?period=2026-05')
        self.assertEqual(foreign.status_code,404)
        item=(await self.http.get(f'/api/v1/checklist/{self.client_b}?period=2026-05')).json()['items'][0]
        response=await self.http.put(f'/api/v1/checklist/{self.client_a}/{item["id"]}?period=2026-05',json={'status':'complete'})
        self.assertEqual(response.status_code,404)

    async def test_forged_actor_and_reset_are_rejected(self):
        item=(await self.http.get(f'/api/v1/checklist/{self.client_a}?period=2026-05')).json()['items'][0]
        response=await self.http.put(f'/api/v1/checklist/{self.client_a}/{item["id"]}?period=2026-05',json={'status':'complete','completed_by':'someone-else'})
        self.assertEqual(response.status_code,422)
        response=await self.http.post(f'/api/v1/checklist/{self.client_a}/reset?period=2026-05')
        self.assertEqual(response.status_code,409)

    async def test_signed_period_and_not_applicable_reason_survive_persistence(self):
        item=(await self.http.get(f'/api/v1/checklist/{self.client_a}?period=2026-05')).json()['items'][0]
        path=f'/api/v1/checklist/{self.client_a}/{item["id"]}?period=2026-05'
        self.assertEqual((await self.http.put(path,json={'status':'na'})).status_code,422)
        response=await self.http.put(path,json={'status':'na','notes':'No activity for this reviewed test period'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['items'][0]['status'],'na')
        period=self.session.execute(select(ClientPeriod).where(ClientPeriod.id==self.period_a)).scalar_one()
        period.status=PeriodStatus.CLOSED
        self.session.commit()
        self.assertEqual((await self.http.put(path,json={'status':'pending'})).status_code,409)
