import unittest
from contextlib import asynccontextmanager
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import JSONB
from fastapi import HTTPException
from app.core.database import Base
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.accounting_work import AccountingReview
from app.services.tally_workspaces import sync_sources, check_shared_source


@compiles(JSONB, 'sqlite')
def jsonb_sqlite(element, compiler, **kwargs):
    return 'JSON'


class Adapter:
    def __init__(self, session):
        self.session = session
    async def execute(self, *args, **kwargs):
        return self.session.execute(*args, **kwargs)
    def add(self, value):
        self.session.add(value)
    async def flush(self):
        self.session.flush()


class TallyWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        Base.metadata.create_all(self.engine, tables=[
            Client.__table__, Document.__table__, Voucher.__table__, AccountingReview.__table__])
        self.session = Session(self.engine, expire_on_commit=False)
        self.db = Adapter(self.session)
        self.root = Client(id='root', tenant_id='firm', name='Example', trn='123')
        self.pc = Client(id='pc', tenant_id='firm', parent_client_id='root',
                         name='Example', trn='123', connector_id='connector')
        self.doc = Document(id='source', tenant_id='firm', client_id='root',
            file_name='invoice.pdf', s3_key='shared/file', content_hash='a'*64,
            status='extracted', extracted_data={'total_amount': 100})
        self.session.add_all([self.root, self.pc, self.doc])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    async def test_shared_evidence_is_idempotent_and_detects_changes(self):
        self.assertEqual((await sync_sources(self.db, self.root, self.pc))['added'], 1)
        self.session.commit()
        copy = self.session.execute(select(Document).where(Document.client_id == 'pc')).scalar_one()
        self.assertEqual(copy.s3_key, self.doc.s3_key)
        self.assertEqual(copy.source_document_id, self.doc.id)
        self.assertEqual((await sync_sources(self.db, self.root, self.pc))['added'], 0)
        await check_shared_source(self.db, copy)
        self.doc.extracted_data = {'total_amount': 200}
        self.session.flush()
        with self.assertRaises(HTTPException):
            await check_shared_source(self.db, copy)
        self.assertEqual((await sync_sources(self.db, self.root, self.pc))['updated'], 1)
        await check_shared_source(self.db, copy)
        self.assertEqual(copy.extracted_data['total_amount'], 200)

    async def test_posted_history_is_never_overwritten(self):
        await sync_sources(self.db, self.root, self.pc)
        self.session.flush()
        copy = self.session.execute(select(Document).where(Document.client_id == 'pc')).scalar_one()
        voucher = Voucher(tenant_id='firm', client_id='pc', document_id=copy.id,
            voucher_type='Purchase', voucher_date=__import__('datetime').date.today(),
            amount=100, status='synced_to_tally')
        self.session.add(voucher)
        self.doc.extracted_data = {'total_amount': 200}
        self.session.flush()
        result = await sync_sources(self.db, self.root, self.pc)
        self.assertEqual(result['blocked'], ['invoice.pdf'])
        self.assertEqual(copy.extracted_data['total_amount'], 100)
        with self.assertRaises(HTTPException):
            await check_shared_source(self.db, copy)
