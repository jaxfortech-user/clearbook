"""Preview, approve and inspect source-bound manufacturing/stock operations."""
import uuid
from datetime import datetime
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,ConfigDict
from sqlalchemy import select
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.client import Client
from app.models.document import Document
from app.models.tally_setup_job import TallySetupJob
from app.services.inventory_transformations import TransformationPlan,fingerprint,preflight
from app.services.extended_accounting import source_hash
from app.services.accounting_jobs import enqueue
from app.services.audit_service import log

router=APIRouter()
class InventoryReview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_updated_at:datetime
    plan:TransformationPlan
    reviewed:bool=False
    review_key:str|None=None

@router.post('/{client_id}/inventory-operations/{document_id}')
async def review_operation(client_id:str,document_id:str,body:InventoryReview,db=Depends(get_db),user=Depends(get_current_user)):
    if user.role!='ca_admin' or not user.tenant_id:raise HTTPException(403,'A company administrator must review inventory operations')
    client=(await db.execute(select(Client).where(Client.id==client_id,Client.tenant_id==user.tenant_id).with_for_update())).scalar_one_or_none()
    doc=(await db.execute(select(Document).where(Document.id==document_id,Document.client_id==client_id,Document.tenant_id==user.tenant_id).with_for_update())).scalar_one_or_none()
    if not client or not doc:raise HTTPException(404,'Company work order not found')
    if doc.updated_at!=body.expected_updated_at:raise HTTPException(409,'Review the latest work-order revision')
    from app.models.voucher import Voucher
    if (await db.execute(select(Voucher.id).where(Voucher.document_id==doc.id,Voucher.status.notin_(['rejected','cancelled_in_tally'])))).first():
        raise HTTPException(409,'A source with a financial voucher cannot also create a stock transformation')
    from app.services.party_resolution import digits,TRN_RE,canonical_digits
    if digits(client.trn) not in TRN_RE.findall(canonical_digits((doc.extracted_data or {}).get('source_text') or '')):
        raise HTTPException(422,'Verify the work order belongs to this company using its printed TRN')
    payload=dict(kind='inventory_transformation',document_id=doc.id,source_hash=source_hash(doc),
        company=client.tally_company,company_guid=client.tally_setup['company_guid'],actor_id=user.id,
        plan=body.plan.model_dump(mode='json'))
    key=fingerprint(payload)
    # A completed approval can be inspected without rechecking already consumed stock.
    if not body.review_key:
        await preflight(db,client,doc,body.plan)
        return {**payload,'review_key':key,'message':'Review both material consumption and output before approval. No stock was changed.'}
    if not body.reviewed or body.review_key!=key:raise HTTPException(409,'The reviewed source or inventory plan changed')
    previous=(await db.execute(select(TallySetupJob).where(TallySetupJob.tenant_id==user.tenant_id,
        TallySetupJob.client_id==client.id,TallySetupJob.request_key==key,TallySetupJob.company_guid==payload['company_guid']))).scalar_one_or_none()
    if previous and previous.state!='cancelled':return {'operation_id':previous.id,'state':previous.state,'progress':previous.progress}
    others=(await db.execute(select(TallySetupJob).where(TallySetupJob.client_id==client.id,
        TallySetupJob.tenant_id==user.tenant_id))).scalars().all()
    if any(r.payload.get('kind')=='inventory_transformation' and r.payload.get('document_id')==doc.id and r.state!='cancelled' for r in others):
        raise HTTPException(409,'This work order already has an inventory operation. Recover or inspect it instead of approving another plan.')
    await preflight(db,client,doc,body.plan)
    # A withdrawn, identical plan is deliberately reapproved using its existing durable row.
    if previous:
        previous.state='approved';previous.progress={}
        previous.payload=payload
        operation=previous
    else:
        operation=TallySetupJob(id=str(uuid.uuid4()),client_id=client.id,tenant_id=user.tenant_id,
        company_guid=payload['company_guid'],request_key=key,payload=payload,state='approved',progress={})
        db.add(operation)
    await db.flush()
    work=await enqueue(db,tenant_id=user.tenant_id,client_id=client.id,actor_id=user.id,
        action='inventory_transform',target_id=operation.id,request_key='inventory:'+operation.id+':'+str(uuid.uuid4()))
    work.approved_fingerprint=key
    await log(db,'document',doc.id,'inventory_transformation_approved',tenant_id=user.tenant_id,
        client_id=client.id,actor=user.email,details={'operation_id':operation.id,**payload})
    await db.commit()
    return {'operation_id':operation.id,'job_id':work.id,'state':work.state}

@router.get('/{client_id}/inventory-operations')
async def operation_history(client_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    client=(await db.execute(select(Client).where(Client.id==client_id,Client.tenant_id==user.tenant_id))).scalar_one_or_none()
    if not client:raise HTTPException(404,'Company not found')
    rows=(await db.execute(select(TallySetupJob).where(TallySetupJob.client_id==client.id,
        TallySetupJob.tenant_id==user.tenant_id).order_by(TallySetupJob.created_at.desc()).limit(200))).scalars().all()
    return [dict(id=r.id,state=r.state,progress=r.progress,plan=r.payload['plan'],document_id=r.payload['document_id'])
        for r in rows if r.payload.get('kind')=='inventory_transformation']

@router.post('/{client_id}/inventory-operations/{operation_id}/withdraw')
async def withdraw_operation(client_id:str,operation_id:str,db=Depends(get_db),user=Depends(get_current_user)):
    from app.models.accounting_work import AccountingJob
    if user.role!='ca_admin' or not user.tenant_id:raise HTTPException(403,'Administrator required')
    operation=(await db.execute(select(TallySetupJob).where(TallySetupJob.id==operation_id,
        TallySetupJob.client_id==client_id,TallySetupJob.tenant_id==user.tenant_id).with_for_update())).scalar_one_or_none()
    if not operation or operation.payload.get('kind')!='inventory_transformation':raise HTTPException(404,'Inventory operation not found')
    if operation.state!='approved':raise HTTPException(409,'Started or posted stock movements require a controlled correction; they cannot be withdrawn')
    works=(await db.execute(select(AccountingJob).where(AccountingJob.target_id==operation.id,
        AccountingJob.action=='inventory_transform',AccountingJob.tenant_id==user.tenant_id).with_for_update())).scalars().all()
    if any(w.state=='running' for w in works):raise HTTPException(409,'The stock operation is running. Wait for verified readback before making a correction')
    operation.state='cancelled'
    for work in works:work.state='done';work.result={'message':'Unstarted inventory approval withdrawn'}
    await log(db,'document',operation.payload['document_id'],'inventory_approval_withdrawn',tenant_id=user.tenant_id,
        client_id=client_id,actor=user.email,details={'operation_id':operation.id})
    await db.commit()
    return {'state':'cancelled','message':'Unstarted inventory approval withdrawn. Source review is available again.'}
