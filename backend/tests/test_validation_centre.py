import os
import uuid
import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from datetime import datetime,timedelta,date
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from sqlalchemy.schema import CreateSchema,DropSchema
from app.core.database import Base,get_db
from app.core.deps import get_current_user
from app.models.client import Client
from app.models.document import Document
from app.models.user import User
from app.models.validation import ValidationRun
from app.models.voucher import Voucher
from app.services import validation_runner as runner
from scripts.accounting_benchmark import template
from scripts.benchmark_schema import Scope

URL=os.getenv("CLEARBOOK_TEST_POSTGRES_URL")
ROOT="/api/v1/validation"


@unittest.skipUnless(URL,"Requires an isolated PostgreSQL service")
class ValidationCentre(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.main import app
        self.schema="validation_"+uuid.uuid4().hex
        self.engine=create_async_engine(URL,execution_options={"schema_translate_map":{None:self.schema}})
        async with self.engine.begin() as conn:
            await conn.execute(CreateSchema(self.schema))
            await conn.run_sync(Base.metadata.create_all)
        self.factory=async_sessionmaker(self.engine,expire_on_commit=False)
        async with self.factory() as db:
            for i in ("alice","bob","junior"):
                db.add(User(id=i,role="ca_staff" if i=="junior" else "ca_admin",tenant_id="firm",email=i+"@test.invalid",hashed_password="-"))
            for cid in ("one","two","foreign"):
                tenant="firm" if cid!="foreign" else "another"
                db.add(Client(id=cid,tenant_id=tenant,name=cid,tally_company=cid,tally_setup={"company_guid":"test"}))
                await db.flush()
                db.add(Document(id=cid,client_id=cid,tenant_id=tenant,file_name="test.pdf",file_type="pdf",
                    status="extracted",content_hash="a"*64,document_type="receipt",
                    extracted_data={"document_type":"receipt","source_text":"MUST NOT LEAK"}))
            await db.commit()
        async def sessions():
            async with self.factory() as db:
                yield db
                await db.commit()
        self.user=SimpleNamespace(id="alice",tenant_id="firm",role="ca_admin")
        self.enterContext(patch.dict(app.dependency_overrides,{get_db:sessions,get_current_user:lambda:self.user}))
        self.enterContext(patch.object(runner,"AsyncSessionLocal",self.factory))
        self.enterContext(patch("app.core.database.AsyncSessionLocal",self.factory))
        self.http=await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app),base_url="http://test"))
        self.body=dict(name="Blind test",mode="current",groups=[
            dict(id=i,catalog="cold",documents=[i]) for i in ("one","two")])
        s=Scope(version=1,tenant="firm",company="one",dataset="one",catalog="cold",sources=[dict(sha256="a"*64,layout="pdf")])
        a=template(s,"current","alice")
        self.answer=dict(fields={**dict.fromkeys(a["fields"]),"document_type":"receipt"},
                         rows={k:[] for k in a["rows"]},links=[],issues=[],vouchers=[])

    async def asyncTearDown(self):
        async with self.engine.begin() as conn:
            await conn.execute(DropSchema(self.schema,cascade=True))
        await self.engine.dispose()

    async def request(self,method,url,status=200,**body):
        res=await self.http.request(method,ROOT+url,**({"json":body} if body else {}))
        self.assertEqual(res.status_code,status,res.text[:350])
        return res.json()

    async def act(self,action,status=200,**kwargs):
        r=await self.request("POST",self.path+"/actions",status,version=self.version,action=action,**kwargs)
        if status==200:
            self.version=r["version"]
        return r

    async def prepare(self):
        r=await self.request("POST","",**self.body)
        self.path="/"+r["id"]
        self.version=r["version"]
        await self.act("submit",409,attested=True)
        await self.request("PUT",self.path,422,version=self.version,answers={"other":self.answer})
        data=dict(version=self.version,answers={"one":self.answer,"two":self.answer})
        r=await self.request("PUT",self.path,**data)
        self.version=r["version"]
        await self.request("PUT",self.path,409,**data)
        await self.act("submit",attested=True)
        await self.act("approve",403,attested=True)
        self.user.id="bob"
        await self.act("approve",409)
        await self.act("approve",attested=True)
        await self.request("PUT",self.path,403,version=self.version,answers=data["answers"])

    async def test_validation_boundaries_and_worker(self):
        self.assertEqual(len((await self.request("GET",""))["companies"]),2)
        self.assertEqual(len((await self.request("GET","/company/one"))["documents"]),1)
        await self.request("POST","",404,**{**self.body,"groups":[dict(id="foreign",catalog="cold",documents=["foreign"])]})
        await self.prepare()
        self.user.tenant_id="another"
        await self.request("GET",self.path,404)
        self.user.tenant_id="firm"
        await self.request("GET",self.path+"/preview/foreign",404)
        self.assertIsNone((await self.request("GET",self.path))["report"])
        await self.act("start")
        await self.act("start",403)
        run=await runner.claim()
        self.assertIsNone(await runner.claim())
        await runner.process(run)
        result=await self.request("GET",self.path)
        self.assertEqual(result["state"],"complete",result["events"])
        self.assertTrue(result["report"]["passed"])
        self.assertEqual(len(result["report"]["results"]),2)
        self.assertNotIn("MUST NOT LEAK",str(result))
        self.version=result["version"]
        new=await self.act("repeat")
        self.assertNotEqual(new["id"],result["id"])
        self.assertEqual(new["state"],"draft")
        async with self.factory() as db:
            self.assertFalse((await db.scalars(select(Voucher))).all())
            self.assertEqual((await db.get(Document,"one")).status,"extracted")

    async def test_validation_paid_consent_cancel_and_expiry(self):
        self.body["mode"]="provider"
        await self.prepare()
        await self.act("start",422)
        await self.act("start",paid=True)
        run=await runner.claim()
        async with self.factory() as db:
            r=await db.get(ValidationRun,run.id)
            r.updated=datetime.utcnow()-timedelta(hours=1)
            await db.commit()
        self.assertIsNone(await runner.claim())
        data=await self.request("GET",self.path)
        self.assertEqual(data["state"],"failed")
        with self.assertRaises(Exception):
            await runner.progress(run,50)
        self.version=data["version"]
        r=await self.act("repeat")
        self.path="/"+r["id"]
        self.assertEqual((await self.act("cancel"))["state"],"cancelled")

    async def test_validation_tally_and_provider(self):
        self.body["mode"]="full"
        self.answer["vouchers"]=[dict(kind="Receipt",date="2026-01-01",currency="AED",entries=[
            dict(ledger="Cash",side="debit",amount="20"),dict(ledger="Sales",side="credit",amount="20")])]
        await self.prepare()
        lines=[dict(ledger_name=k,is_debit=k=="Cash",amount=20) for k in ["Cash","Sales"]]
        async with self.factory() as db:
            db.add(Voucher(id="posted",document_id="one",tenant_id="firm",client_id="one",
                voucher_date=date(2026,1,1),voucher_type="Receipt",status="posted_to_tally",amount=20,
                tally_verification={"verified":True},tally_verified_at=datetime.utcnow(),tally_voucher_id="1",
                ledger_entries=lines,approved_entries=lines))
            await db.commit()
        await self.act("start",paid=True)
        run=await runner.claim()
        import xml.etree.ElementTree as ET
        xml="""<ENVELOPE><COLLECTION><VOUCHER REMOTEID="posted"><DATE>20260101</DATE>
        <VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME><MASTERID>1</MASTERID>
        <LEDGERENTRIES.LIST><LEDGERNAME>Cash</LEDGERNAME><AMOUNT>-20</AMOUNT></LEDGERENTRIES.LIST>
        <LEDGERENTRIES.LIST><LEDGERNAME>Sales</LEDGERNAME><AMOUNT>20</AMOUNT></LEDGERENTRIES.LIST>
        </VOUCHER></COLLECTION></ENVELOPE>"""
        with patch.object(runner,"source_bytes",return_value=b"x"),patch.object(runner,"extract",return_value={"document_type":"receipt"}),\
             patch("app.services.linked_tally.TallyGateway.object",new=AsyncMock(return_value=ET.fromstring("<COMPANY><GUID>test</GUID></COMPANY>"))),\
             patch("app.core.tally_routing.route_tally_xml",new=AsyncMock(return_value=xml)) as verify:
            await runner.process(run)
        data=await self.request("GET",self.path)
        self.assertEqual(data["state"],"complete",data["events"])
        self.assertEqual(verify.await_count,1)
        self.assertIn("<TALLYREQUEST>Export</TALLYREQUEST>",verify.await_args.args[1])
        results=data["report"]["results"]
        self.assertEqual(len(results),8)
        self.assertEqual([r["passed"] for r in results if r["assessment"]=="tally"],[True,False])
        self.assertFalse(any(r["passed"] for r in results if r["assessment"]=="first_pass"))
        from app.api.v1.vouchers import _verify_tally_voucher
        for raw in (xml.replace("-20<","-20.001<"),xml.replace("<DATE>","<ISCANCELLED>Yes</ISCANCELLED><DATE>")):
            with patch("app.core.tally_routing.route_tally_xml",new=AsyncMock(return_value=raw)):
                check=await _verify_tally_voucher(SimpleNamespace(),"Example","posted",date(2026,1,1),
                    entries=lines,voucher_type="Receipt",validation_only=True)
                self.assertFalse(check["verified"])

    async def test_validation_revision_and_source_drift(self):
        await self.prepare()
        async with self.factory() as db:
            item=await db.get(Document,"one")
            item.content_hash="b"*64
            await db.commit()
        await self.act("start",409)
        await self.request("GET",self.path+"/preview/one",404)
        self.user.role="ca_staff"
        await self.act("start",403)

    async def test_validation_return_and_reassignment(self):
        r=await self.request("POST","",**self.body)
        self.path="/"+r["id"]
        data=await self.request("PUT",self.path,version=r["version"],answers={"one":self.answer,"two":self.answer})
        self.version=data["version"]
        await self.act("submit",attested=True)
        self.user.id="bob"
        await self.act("return",422)
        self.assertEqual((await self.act("return",note="Check date"))["state"],"draft")
        await self.request("PUT",self.path,403,version=self.version,answers={"one":self.answer})
        self.user.id="alice"
        self.answer["fields"]["document_number"]="100"
        response=await self.request("PUT",self.path,version=self.version,answers={"one":self.answer})
        self.version=response["version"]
        await self.act("submit",attested=True)
        self.user.id="bob"
        await self.act("approve",attested=True)
        await self.act("start")
        await runner.process(await runner.claim())
        data=await self.request("GET",self.path)
        self.version=data["version"]
        await self.act("assign",422,document="one",assignee="junior",note="Check")
        await self.act("assign",document="one",assignee="alice",note="Check")
        await self.act("resolve",403,document="one",note="Reconciled")
        self.user.id="alice"
        await self.act("resolve",document="one",note="Missing")
        self.assertEqual(data["report"],(await self.request("GET",self.path))["report"])
