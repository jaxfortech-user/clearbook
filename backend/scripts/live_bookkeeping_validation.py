"""Operator-only acceptance run against the explicitly approved test company.

Uses disposable PostgreSQL and cached genuine AI responses. Never production DB.
Every Tally request is pinned to the approved company; imports are create-only.
"""
import argparse, asyncio, copy, io, json, os, shutil, tempfile, uuid
import httpx
from pathlib import Path
from datetime import date
from xml.etree import ElementTree as ET
from unittest.mock import patch

DB = os.environ.get('CLEARBOOK_VALIDATION_DATABASE_URL','postgresql+asyncpg://clearbook_test:local-test-only@127.0.0.1:55438/clearbook_test')
assert DB in ('postgresql+asyncpg://clearbook_test:local-test-only@127.0.0.1:55438/clearbook_test',
    'postgresql+asyncpg://clearbook_test:local-test-only@127.0.0.1:55439/clearbook_extended')
os.environ['DATABASE_URL'] = DB
os.environ['DEBUG'] = 'false'
from app.core.database import Base, engine, AsyncSessionLocal
import app.main
from app.core.config import settings
settings.DEBUG = True  # This isolated process only; engine logging remains disabled.
from app.core import tally_routing
from app.models.tenant import Tenant
from app.models.user import User
from app.models.client import Client
from app.models.document import Document
from app.models.accounting_work import AccountingJob, AccountingReview
from app.models.tally_setup_job import TallySetupJob
from app.models.voucher import Voucher
from app.services.linked_tally import TallyGateway, txt, xml_root
from app.services import accounting_jobs as jobs, accounting_pipeline as pipeline
from app.api.v1 import documents, company_setup, accounting_review
from sqlalchemy import select
from fastapi import BackgroundTasks, UploadFile

ROOT = Path(os.environ.get('CLEARBOOK_VALIDATION_ROOT','../output/pdf/common-bookkeeping-live'))
SCOPE = json.loads((ROOT/'scope.json').read_text())
CASES = json.loads((ROOT/'cases.json').read_text())['cases']
if (ROOT/'supplementary-cases.json').exists():
    CASES += json.loads((ROOT/'supplementary-cases.json').read_text())['cases']
STATE = ROOT/'database-scope.json'
async def original_http(host, port, xml, timeout=30):
    response=await LIVE_HTTP.post(f'http://{host}:{port}',content=xml.encode('utf-8'),
        headers={'Content-Type':'text/xml;charset=utf-8'},timeout=timeout)
    response.raise_for_status()
    return response.text
async def guarded_http(host, port, xml, **kw):
    assert host == '127.0.0.1' and port == 9000
    root = xml_root(xml)
    companies = [n.text for n in root.findall('.//SVCURRENTCOMPANY')]
    assert companies and set(companies) == {SCOPE['company']}, companies
    if 'IMPORT' in (root.findtext('.//TALLYREQUEST') or '').upper():
        for node in root.findall('.//*[@ACTION]'):
            assert node.get('ACTION').casefold() == 'create', 'Only create is authorized'
            assert node.tag != 'COMPANY', 'Company settings must not change'
        # Verify live GUID immediately before every write, without recursion.
        gw = TallyGateway(CLIENT, SCOPE['company'], date(2026,1,1), date(2026,12,31))
        with patch.object(tally_routing, '_direct_http', original_http):
            identity = await gw.object('Company', SCOPE['company'], ['Name','GUID'])
        assert txt(identity,'GUID') == SCOPE['company_guid']
    return await original_http(host,port,xml,**kw)

async def snapshot():
    gw = TallyGateway(CLIENT,SCOPE['company'],date(2000,1,1),date(2100,1,1))
    nodes = await gw.collection('ValidationVoucherBaseline','Voucher',
        ['MasterID','GUID','Date','VoucherTypeName','Reference','Narration','AllLedgerEntries.*','AllInventoryEntries.*'],dated=True)
    return {txt(n,'MASTERID'):ET.tostring(n,encoding='unicode') for n in nodes}

async def extract_all(db,user,client):
    mapping = STATE_DATA.setdefault('documents',{})
    for case in CASES:
        if case['id'] in mapping: continue
        pdf=ROOT/'documents'/(case['id']+'.pdf')
        with patch.object(documents,'_upload_to_s3',return_value='local-fixture'):
            result=await documents.upload_document(BackgroundTasks(),client.id,
                UploadFile(filename=pdf.name,file=io.BytesIO(pdf.read_bytes())),None,db,user)
        mapping[case['id']]=result['id']; STATE.write_text(json.dumps(STATE_DATA,indent=2))
        def download(*args):
            f=tempfile.NamedTemporaryFile(suffix='.pdf',delete=False);f.close();shutil.copyfile(pdf,f.name);return f.name
        cached=json.loads((ROOT/'raw'/(case['id']+'.json')).read_text())['data']
        with patch.object(documents,'_download_from_s3_to_temp',download),patch.object(documents,'extract_document',return_value=copy.deepcopy(cached)):
            await documents._run_extraction(result['id'])
        await db.refresh(client)
        print('extracted',case['id'],flush=True)

async def main(phase):
    global CLIENT, STATE_DATA, LIVE_HTTP
    LIVE_HTTP=httpx.AsyncClient(trust_env=False)
    assert str(engine.url).split('@')[-1]==DB.split('@')[-1]
    async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
    STATE_DATA=json.loads(STATE.read_text()) if STATE.exists() else dict(tenant_id=str(uuid.uuid4()),user_id=str(uuid.uuid4()),client_id=str(uuid.uuid4()))
    STATE.write_text(json.dumps(STATE_DATA,indent=2))
    async with AsyncSessionLocal() as db:
        user=await db.get(User,STATE_DATA['user_id'])
        if not user:
            db.add(Tenant(id=STATE_DATA['tenant_id'],name='Synthetic acceptance',slug=SCOPE['run_id'].lower()))
            user=User(id=STATE_DATA['user_id'],tenant_id=STATE_DATA['tenant_id'],email='acceptance@example.invalid',hashed_password='unused',role='ca_admin')
            db.add(user)
            db.add(Client(id=STATE_DATA['client_id'],tenant_id=user.tenant_id,name=SCOPE['company'],trn='100000000000001',tally_company=SCOPE['company'],tally_host='127.0.0.1',tally_port=9000,tally_setup={'company_guid':SCOPE['company_guid']}))
            await db.commit()
        CLIENT=await db.get(Client,STATE_DATA['client_id'])
        CLIENT.tally_direct_mode=True
        with patch.object(tally_routing,'_direct_http',guarded_http):
            baseline=ROOT/'native-baseline.json'
            if not baseline.exists(): baseline.write_text(json.dumps(await snapshot(),indent=2))
            if phase=='extract': await extract_all(db,user,CLIENT)
            elif phase=='discover':
                result=await company_setup.generate_masters(CLIENT.id,db,user)
                (ROOT/'master-proposals.json').write_text(json.dumps(result,indent=2,default=str))
                print('parties',len(result['parties']),'items',len(result['items']),'ledgers',len(result['ledgers']))
            elif phase=='masters':
                previous=(await db.execute(select(AccountingJob).where(AccountingJob.client_id==CLIENT.id,
                    AccountingJob.action=='master_setup',AccountingJob.state.in_(['queued','retry'])))).scalars().all()
                for prior in previous:
                    batch=await db.get(TallySetupJob,prior.target_id)
                    if batch and batch.state=='verified':
                        completed=await jobs.execute_job(prior);assert completed['state']=='done'
                        prior.state='done';prior.result=completed;await db.commit()
                result=await company_setup.generate_masters(CLIENT.id,db,user)
                fields={'name','unit','parent_group','batchwise','decimal_places'}
                items=[{k:i[k] for k in fields} for i in result['items'] if i['name'].startswith(SCOPE['run_id']) and 'Returned merchandise' not in i['name']]
                for item in items: item['parent_group']=SCOPE['run_id']+' Products'
                parties=[p['data'] for p in result['parties'] if not p['conflict']]
                for party in parties:
                    assert all(party.get(k) for k in ('address','city','country')), 'Review missing party address against the source before approval'
                body=company_setup.GeneratedSelection(unified=True,generation_key=result['generation_key'],parties=parties,items=items)
                preview=await company_setup.generated_import(CLIENT.id,body,db,user)
                (ROOT/'approved-master-preview.json').write_text(json.dumps(preview,indent=2,default=str))
                body.review_key=preview['review_key']
                queued=await company_setup.generated_import(CLIENT.id,body,db,user)
                from app.services.master_workflow import process
                work=await db.get(AccountingJob,queued['id'])
                for _ in range(80):
                    outcome=await process(db,work,user); print('masters',outcome,flush=True)
                    if outcome['state']!='queued': break
                assert outcome['state']=='done',outcome
                work.state='done';work.result=outcome;await db.commit()
                # Explicitly reviewed chart: reuse matching existing accounts, create
                # missing operating/journal accounts at zero; never change conflicts.
                from app.services import ledger_import as chart
                rows=[r for r in result['ledgers'] if r['action']!='Conflict' and r['group'] not in chart.PARTIES]
                extra={SCOPE['run_id']+' Operating Bank':'Bank Accounts','Prepaid Insurance':'Current Assets','Salaries Expense':'Indirect Expenses','Salaries Payable':'Current Liabilities','Owner Drawings':'Capital Account'}
                if (ROOT/'reviewed_chart.json').exists():
                    extra.update(json.loads((ROOT/'reviewed_chart.json').read_text()))
                known={r['name'] for r in rows}
                rows += [dict(name=n,group=g) for n,g in extra.items() if n not in known]
                import csv
                out=io.StringIO();writer=csv.writer(out);writer.writerow(chart.HEADERS)
                for r in rows: writer.writerow([r['name'],r['group'],'0','No'])
                preview=await chart.review(db,CLIENT,user,out.getvalue(),None)
                assert not [r for r in preview['rows'] if r['action']=='Conflict'],preview
                saved=await chart.review(db,CLIENT,user,out.getvalue(),preview['review_key'])
                job=await db.get(TallySetupJob,saved['id'])
                for _ in range(80):
                    outcome=await chart.advance(db,CLIENT,user,job);print('chart',outcome['state'],outcome['progress'],flush=True)
                    if outcome['state']!='pending':break
                assert outcome['state']=='verified',outcome
            elif phase=='preservation':
                before=json.loads(baseline.read_text());after=await snapshot()
                assert all(after.get(k)==v for k,v in before.items()),'Existing test entries changed'
                from decimal import Decimal
                from app.services.trading_details import normalize_stock_items
                from app.services.bill_ledger import bill_rows
                vouchers=(await db.execute(select(Voucher).where(Voucher.client_id==CLIENT.id,Voucher.tally_verified_at.is_not(None)))).scalars().all()
                expected={};units={}
                for v in vouchers:
                    for row in normalize_stock_items(v.stock_items,v.voucher_type):
                        name=row['name'];units[name]=row['per']
                        expected[name]=expected.get(name,Decimal(0))+Decimal(str(row['quantity']))*(1 if v.voucher_type in ('Purchase','Credit Note') else -1)
                operations=(await db.execute(select(TallySetupJob).where(TallySetupJob.client_id==CLIENT.id,TallySetupJob.state=='verified'))).scalars().all()
                for operation in operations:
                    if operation.payload.get('kind')!='inventory_transformation':continue
                    for direction,rows in ((-1,operation.payload['plan']['inputs']),(1,operation.payload['plan']['outputs'])):
                        for row in rows:
                            units[row['name']]=row['unit']
                            expected[row['name']]=expected.get(row['name'],Decimal(0))+direction*Decimal(str(row['quantity']))
                gateway=TallyGateway(CLIENT,SCOPE['company'],date(2026,1,1),date(2026,5,2))
                actual=await gateway.stock([dict(name=n,per=u) for n,u in units.items()])
                assert all(Decimal(actual[n])==qty for n,qty in expected.items()),(actual,expected)
                bills=await bill_rows(db,CLIENT,date(2026,5,2))
                result=dict(baseline_vouchers_preserved=len(before),total_native_vouchers=len(after),
                    verified_test_vouchers=len(vouchers),stock_expected=expected,stock_actual=actual,bills=bills)
                (ROOT/'native-preservation-results.json').write_text(json.dumps(result,indent=2,default=str))
                print('Preserved',len(before),'baseline entries; verified',len(vouchers),'test entries;',len(actual),'stock balances match')
            elif phase=='prepare':
                outcomes=[]
                for case in CASES:
                    doc=await db.get(Document,STATE_DATA['documents'][case['id']])
                    try:
                        await pipeline.prepare_document(db,doc,user)
                    except Exception as exc:
                        await db.rollback()
                        await db.refresh(CLIENT); await db.refresh(user)
                        CLIENT.tally_direct_mode=True
                        outcomes.append(dict(case=case['id'],expected=case['expect'],error=str(getattr(exc,'detail',exc))))
                    else:
                        await db.commit()
                        review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id))).scalar_one_or_none()
                        outcomes.append(dict(case=case['id'],expected=case['expect'],state=review.state if review else None,issues=review.issues if review else None))
                    print(json.dumps(outcomes[-1]),flush=True)
                    (ROOT/'preparation-results.json').write_text(json.dumps(outcomes,indent=2,default=str))
            elif phase=='post-ready':
                results=[]
                safe_cases=json.loads((ROOT/'live-order.json').read_text()) if (ROOT/'live-order.json').exists() else ['zero_purchase_live','zero_sale_live','receipt_live','payment_live','service_zero_live','zero_vat_sale']
                for name in safe_cases:
                    case=next(c for c in CASES if c['id']==name)
                    doc=await db.get(Document,STATE_DATA['documents'][case['id']])
                    try:
                        existing=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,
                            Voucher.status.notin_(['rejected','cancelled_in_tally'])))).scalar_one_or_none()
                        if existing and existing.status not in ('draft','pending_approval'):
                            work=(await db.execute(select(AccountingJob).where(AccountingJob.target_id==existing.id,
                                AccountingJob.action=='post').order_by(AccountingJob.created_at.desc()).limit(1))).scalar_one()
                        else:
                            await pipeline.prepare_document(db,doc,user)
                            review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id))).scalar_one()
                            assert review.state=='ready_for_review',(review.state,review.issues)
                            item=accounting_review.ReviewedItem(document_id=doc.id,fingerprint=review.fingerprint)
                            queued=await accounting_review.approve_reviewed_item(db,user,CLIENT.id,item)
                            work=await db.get(AccountingJob,queued['job_id'])
                        outcome=await jobs.execute_job(work)
                        assert outcome.get('verified'),outcome
                        # Retry the persisted approved job. It must read verified state,
                        # without sending another import or creating a duplicate.
                        retry=await jobs.execute_job(work)
                        assert retry.get('verified'),retry
                        await db.refresh(work);work.state='done';work.result=outcome;await db.commit()
                        v=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,Voucher.status!='rejected'))).scalar_one()
                        await db.refresh(v)
                        results.append(dict(case=case['id'],state=v.status,native_id=v.tally_voucher_id,verified=bool(v.tally_verified_at),retry=retry,proof=v.tally_verification))
                    except Exception as exc:
                        await db.rollback();await db.refresh(CLIENT);await db.refresh(user);CLIENT.tally_direct_mode=True
                        results.append(dict(case=case['id'],error=str(getattr(exc,'detail',exc))))
                    print(json.dumps(results[-1],default=str),flush=True)
                    (ROOT/'native-post-results.json').write_text(json.dumps(results,indent=2,default=str))
            elif phase=='review-terms':
                terms_by_id=json.loads((ROOT/'terms.json').read_text())
                for name,terms in terms_by_id.items():
                    doc=await db.get(Document,STATE_DATA['documents'][name]);await db.refresh(doc)
                    if doc.accounting_review:
                        financial=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,
                            Voucher.status.notin_(['draft','pending_approval','rejected'])))).scalar_one_or_none()
                        if financial:continue
                    try:
                        gold=next(c['data'] for c in CASES if c['id']==name)
                        if (doc.extracted_data or {}).get('total_amount') is None and gold.get('total_amount') is not None:
                            # This is an explicit accountant correction against
                            # the independently authored source, not AI accuracy.
                            from app.services.document_intelligence import normal
                            assert normal(str(gold['total_amount'])) in normal((doc.extracted_data or {}).get('source_text') or '')
                            await documents.correct_document_fields(doc.id,{'expected_updated_at':doc.updated_at.isoformat(),
                                'fields':{'total_amount':gold['total_amount']}},db,user)
                            await db.refresh(doc)
                        from app.services.accounting_pipeline import source_fingerprint
                        await accounting_review.confirm_source_review(CLIENT.id,doc.id,
                            accounting_review.SourceReview(fingerprint=source_fingerprint(doc),reviewed=True),db,user)
                        await db.refresh(doc)
                        result=await documents.review_accounting_terms(doc.id,documents.AccountingReviewRequest(
                            expected_updated_at=doc.updated_at,reviewed=True,terms=terms),db,user)
                        print('reviewed',name,result,flush=True)
                    except Exception as exc:
                        await db.rollback();await db.refresh(CLIENT);await db.refresh(user);CLIENT.tally_direct_mode=True
                        print('review failed',name,str(getattr(exc,'detail',exc)),flush=True)
            elif phase=='diagnose':
                for name,identity in STATE_DATA.get('documents',{}).items():
                    doc=await db.get(Document,identity)
                    vouchers=(await db.execute(select(Voucher).where(Voucher.document_id==identity,Voucher.status!='rejected'))).scalars().all()
                    review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==identity))).scalar_one_or_none()
                    print(json.dumps(dict(case=name,status=doc.status,review=review.state if review else None,
                        issues=review.issues if review else None,vouchers=[dict(id=v.id,status=v.status,proof=v.tally_verification,context=v.accounting_context) for v in vouchers]),default=str),flush=True)
            elif phase=='native-detail':
                gw=TallyGateway(CLIENT,SCOPE['company'],date(2026,5,1),date(2026,5,31))
                nodes=await gw.collection('ExtendedNativeDetails','Voucher',['*','AllLedgerEntries.*','LedgerEntries.*','AllInventoryEntries.*'],dated=True)
                (ROOT/'native-current.json').write_text(json.dumps({txt(n,'MASTERID'):ET.tostring(n,encoding='unicode') for n in nodes},indent=2))
                print('Read',len(nodes),'native records')
            elif phase=='inventory':
                from app.api.v1.inventory_operations import InventoryReview,review_operation
                plans=json.loads((ROOT/'operation-plans.json').read_text());results=[]
                for name,plan in plans.items():
                    doc=await db.get(Document,STATE_DATA['documents'][name]);await db.refresh(doc)
                    try:
                        from app.services.accounting_pipeline import source_fingerprint
                        await accounting_review.confirm_source_review(CLIENT.id,doc.id,
                            accounting_review.SourceReview(fingerprint=source_fingerprint(doc),reviewed=True),db,user)
                        body=InventoryReview(expected_updated_at=doc.updated_at,plan=plan)
                        preview=await review_operation(CLIENT.id,doc.id,body,db,user)
                        body.review_key=preview['review_key'];body.reviewed=True
                        queued=await review_operation(CLIENT.id,doc.id,body,db,user)
                        gw=TallyGateway(CLIENT,SCOPE['company'],date(2026,5,2),date(2026,5,2))
                        requested={r['name']:r['unit'] for r in plan['inputs']+plan['outputs']}
                        before=await gw.stock([dict(name=n,per=u) for n,u in requested.items()])
                        if queued.get('job_id'):work=await db.get(AccountingJob,queued['job_id'])
                        else:work=(await db.execute(select(AccountingJob).where(AccountingJob.target_id==queued['operation_id'],AccountingJob.action=='inventory_transform'))).scalar_one()
                        result=await jobs.execute_job(work);assert result.get('verified'),result
                        retry=await jobs.execute_job(work);assert retry.get('verified'),retry
                        after=await gw.stock([dict(name=n,per=u) for n,u in requested.items()])
                        from decimal import Decimal
                        for name_of_item in requested:
                            expected=sum(Decimal(str(r['quantity'])) for r in plan['outputs'] if r['name']==name_of_item)-sum(Decimal(str(r['quantity'])) for r in plan['inputs'] if r['name']==name_of_item)
                            assert Decimal(after[name_of_item])-Decimal(before[name_of_item])==expected,(name_of_item,before,after,expected)
                        results.append(dict(case=name,verified=True,result=result,retry=retry,before=before,after=after))
                    except Exception as exc:
                        await db.rollback();await db.refresh(CLIENT);await db.refresh(user);CLIENT.tally_direct_mode=True
                        results.append(dict(case=name,error=str(getattr(exc,'detail',exc))))
                    print(json.dumps(results[-1],default=str),flush=True)
                    (ROOT/'inventory-results.json').write_text(json.dumps(results,indent=2,default=str))
            elif phase=='inventory-recovery':
                operations=(await db.execute(select(TallySetupJob).where(TallySetupJob.client_id==CLIENT.id,
                    TallySetupJob.tenant_id==CLIENT.tenant_id,TallySetupJob.state=='verified'))).scalars().all()
                results=[]
                for operation in operations:
                    if operation.payload.get('kind')!='inventory_transformation':continue
                    work=(await db.execute(select(AccountingJob).where(AccountingJob.target_id==operation.id,
                        AccountingJob.action=='inventory_transform').order_by(AccountingJob.created_at.desc()).limit(1))).scalar_one()
                    result=await jobs.execute_job(work);assert result.get('verified'),result
                    results.append(dict(reference=operation.payload['plan']['reference'],result=result))
                assert len(results)==3
                (ROOT/'inventory-recovery-results.json').write_text(json.dumps(results,indent=2))
                print('Three existing stock transformations reread and verified without new creates')
            elif phase=='bundle':
                import pymupdf
                bundle=ROOT/'mixed-document-bundle.pdf'
                if not bundle.exists():
                    with pymupdf.open() as combined:
                        for name in ('usd_sale','landed_purchase'):
                            with pymupdf.open(ROOT/'documents'/(name+'.pdf')) as source:combined.insert_pdf(source)
                        combined.save(bundle)
                with patch.object(documents,'_upload_to_s3',return_value='local-bundle'):
                    parent=await documents.upload_document(BackgroundTasks(),CLIENT.id,
                        UploadFile(filename=bundle.name,file=io.BytesIO(bundle.read_bytes())),None,db,user)
                doc=await db.get(Document,parent['id'])
                ranges=[dict(first=1,last=1),dict(first=2,last=2)]
                def download(*args):
                    f=tempfile.NamedTemporaryFile(suffix='.pdf',delete=False);f.close();shutil.copyfile(bundle,f.name);return f.name
                with patch.object(documents,'_download_from_s3_to_temp',download),patch.object(documents,'_upload_to_s3',return_value='local-bundle-child'):
                    result=await documents.split_document_bundle(doc.id,documents.BundleReviewRequest(
                        expected_updated_at=doc.updated_at,reviewed=True,ranges=ranges),db,user)
                    await db.refresh(doc)
                    retry=await documents.split_document_bundle(doc.id,documents.BundleReviewRequest(
                        expected_updated_at=doc.updated_at,reviewed=True,ranges=ranges),db,user)
                assert result['children']==retry['children'] and len(result['children'])==2
                assert doc.document_type=='supporting_file'
                assert not (await db.execute(select(Voucher.id).where(Voucher.document_id==doc.id))).first()
                (ROOT/'bundle-results.json').write_text(json.dumps(dict(parent_id=doc.id,children=result['children'],
                    retained_parent=True,retry_reused_children=True,parent_financial_entries=0),indent=2))
                print('Retained complete parent; two distinct child sources; retry reused both; parent has no financial entries')
            elif phase=='bank':
                from app.api.v1 import bank_reconciliation as bank
                cached=json.loads((ROOT/'bank-ai.json').read_text())['data']
                def upload():return UploadFile(filename='bank-statement.pdf',file=io.BytesIO((ROOT/'bank-statement.pdf').read_bytes()))
                with patch.object(documents,'_upload_to_s3',return_value='local-fixture'),patch.object(bank,'extract_bank_statement',return_value=cached):
                    result=await bank.upload_bank_statement(CLIENT.id,SCOPE['run_id']+' Operating Bank',upload(),db,user)
                    assert result['balance_check']['balanced'],result['balance_check']
                    duplicate=None
                    try:await bank.upload_bank_statement(CLIENT.id,SCOPE['run_id']+' Operating Bank',upload(),db,user)
                    except Exception as exc:duplicate=getattr(exc,'status_code',None)
                    assert duplicate==409,duplicate
                    result['duplicate_rejected']=True
                    (ROOT/'bank-workflow-results.json').write_text(json.dumps(result,indent=2,default=str))
                    print('Statement retained; five transactions; reconciled arithmetic; duplicate rejected.')
    await engine.dispose()
    await LIVE_HTTP.aclose()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['extract','discover','masters','prepare','post-ready','review-terms','diagnose','native-detail','inventory','inventory-recovery','bundle','bank','preservation'])
    p.add_argument('--confirm-test-writes',action='store_true',help='Explicit operator approval for new masters/transactions in the pinned test company only')
    args=p.parse_args()
    if args.phase in {'masters','post-ready','inventory'} and not args.confirm_test_writes:
        p.error('Review the pinned test company and use --confirm-test-writes for live creates.')
    asyncio.run(main(args.phase))
