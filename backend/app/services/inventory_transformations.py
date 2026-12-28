"""Reviewed, recoverable stock transformations. No implied financial journal."""
import copy,hashlib,json
from datetime import date,datetime
from decimal import Decimal,ROUND_HALF_UP
from typing import Literal
from xml.etree import ElementTree as ET
from pydantic import BaseModel,ConfigDict,Field,model_validator
from fastapi import HTTPException
from sqlalchemy import select
from app.models.client import Client
from app.models.document import Document
from app.models.tally_setup_job import TallySetupJob
from app.services.extended_accounting import source_hash,money,rounded
from app.services.linked_tally import TallyGateway,company_post_lock,identity,txt,active,quantity
from app.services.trading_details import require_xml_text

class TransformationLine(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    name:str=Field(min_length=1,max_length=255)
    unit:str=Field(min_length=1,max_length=32)
    quantity:Decimal=Field(gt=0,max_digits=18,decimal_places=6)
    value:Decimal=Field(gt=0,max_digits=15,decimal_places=2)
    godown:str=Field(min_length=1,max_length=255)
    batch:str=Field(default='Primary Batch',max_length=255)
    source_quantity:Decimal|None=Field(default=None,gt=0,max_digits=18,decimal_places=6)
    source_unit:str|None=Field(default=None,max_length=32)
    units_per_source_unit:Decimal=Field(default=Decimal(1),gt=0,max_digits=18,decimal_places=6)
    conversion_evidence:str|None=Field(default=None,max_length=1000)
    manufactured_on:date|None=None
    expires_on:date|None=None
    @model_validator(mode='after')
    def conversion(self):
        require_xml_text(v for v in self.model_dump().values() if isinstance(v,str))
        if self.source_unit and self.source_unit!=self.unit:
            if not self.conversion_evidence or self.source_quantity is None or self.source_quantity*self.units_per_source_unit!=self.quantity:
                raise ValueError('Review an exact source-to-base-unit conversion and its evidence')
        elif self.units_per_source_unit!=1 or self.source_quantity is not None and self.source_quantity!=self.quantity:
            raise ValueError('Matching source/base units must have the same quantity')
        if self.manufactured_on and self.expires_on and self.expires_on<self.manufactured_on:
            raise ValueError('Expiry precedes manufacture')
        return self

class TransformationPlan(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    kind:Literal['manufacture','assemble','disassemble','transfer']
    reference:str=Field(min_length=1,max_length=255)
    day:date
    basis_evidence:str=Field(min_length=1,max_length=2000)
    inputs:list[TransformationLine]=Field(min_length=1,max_length=100)
    outputs:list[TransformationLine]=Field(min_length=1,max_length=100)
    @model_validator(mode='after')
    def reconcile(self):
        require_xml_text([self.reference,self.basis_evidence])
        if sum(x.value for x in self.inputs)!=sum(x.value for x in self.outputs):
            raise ValueError('Consumed and produced values must match; financial overhead needs its own approved accounting source')
        for lines in (self.inputs,self.outputs):
            keys=[(x.name,x.unit,x.godown,x.batch) for x in lines]
            if len(keys)!=len(set(keys)):raise ValueError('Combine repeated item/location/batch rows before review')
            if any(x.expires_on and x.expires_on<self.day for x in lines):raise ValueError('Expired lots cannot be consumed or produced by this workflow')
        if self.kind=='transfer':
            def totals(rows):
                out={}
                for r in rows:out[(r.name,r.unit)]=out.get((r.name,r.unit),Decimal(0))+r.quantity
                return out
            if totals(self.inputs)!=totals(self.outputs):raise ValueError('A stock transfer preserves item quantities and units')
        return self

def fingerprint(value):return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()

async def source_is_protected(db,doc):
    rows=(await db.execute(select(TallySetupJob).where(TallySetupJob.client_id==doc.client_id,
        TallySetupJob.tenant_id==doc.tenant_id,TallySetupJob.state.in_(['approved','writing','verified'])))).scalars().all()
    return any(r.payload.get('kind')=='inventory_transformation' and r.payload.get('document_id')==doc.id for r in rows)

async def require_editable_source(db,doc):
    if await source_is_protected(db,doc):
        raise HTTPException(409,'This source supports an approved or posted inventory operation. Withdraw an unstarted approval or use a controlled stock correction.')

def build_xml(company,remote_id,plan):
    from app.api.v1.tally import _xml_escape as esc
    lines=[]
    for consumed,rows in ((True,plan.inputs),(False,plan.outputs)):
        for row in rows:
            # Stock Journal source is an outward quantity (credit inventory);
            # destination is inward (debit inventory), like a sale/purchase.
            tag='INVENTORYENTRIESOUT.LIST' if consumed else 'INVENTORYENTRIESIN.LIST'
            sign=Decimal(1) if consumed else Decimal(-1)
            rate=(row.value/row.quantity).quantize(Decimal('.000001'),rounding=ROUND_HALF_UP)
            batch_date=(f'<MFDON>{row.manufactured_on:%Y%m%d}</MFDON>' if row.manufactured_on else '')+(f'<EXPIRYPERIOD>{row.expires_on:%d-%b-%Y}</EXPIRYPERIOD>' if row.expires_on else '')
            lines.append(f'<{tag}><STOCKITEMNAME>{esc(row.name)}</STOCKITEMNAME><ISDEEMEDPOSITIVE>{"No" if consumed else "Yes"}</ISDEEMEDPOSITIVE><RATE>{rate}/{esc(row.unit)}</RATE><AMOUNT>{sign*row.value:.2f}</AMOUNT><ACTUALQTY>{row.quantity} {esc(row.unit)}</ACTUALQTY><BILLEDQTY>{row.quantity} {esc(row.unit)}</BILLEDQTY><BATCHALLOCATIONS.LIST><GODOWNNAME>{esc(row.godown)}</GODOWNNAME><BATCHNAME>{esc(row.batch)}</BATCHNAME><AMOUNT>{sign*row.value:.2f}</AMOUNT><ACTUALQTY>{row.quantity} {esc(row.unit)}</ACTUALQTY><BILLEDQTY>{row.quantity} {esc(row.unit)}</BILLEDQTY>{batch_date}</BATCHALLOCATIONS.LIST></{tag}>')
    return f'<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{esc(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER REMOTEID="{remote_id}" VCHTYPE="Stock Journal" ACTION="Create" OBJVIEW="Consumption Voucher View"><GUID>{remote_id}</GUID><DATE>{plan.day:%Y%m%d}</DATE><EFFECTIVEDATE>{plan.day:%Y%m%d}</EFFECTIVEDATE><VOUCHERTYPENAME>Stock Journal</VOUCHERTYPENAME><PERSISTEDVIEW>Consumption Voucher View</PERSISTEDVIEW><ISINVOICE>No</ISINVOICE><REFERENCE>{esc(plan.reference)}</REFERENCE><NARRATION>{esc(plan.reference+" Reviewed "+plan.kind+"; "+plan.basis_evidence)}</NARRATION>{"".join(lines)}</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>'

def inventory_rows(node):
    rows=node.findall('ALLINVENTORYENTRIES.LIST')
    if rows:return rows
    return node.findall('INVENTORYENTRIESIN.LIST')+node.findall('INVENTORYENTRIESOUT.LIST')

def verify_node(node,remote_id,plan):
    wanted={}
    for consumed,rows in ((True,plan.inputs),(False,plan.outputs)):
        for r in rows:wanted[(r.name,r.unit.casefold(),r.godown,r.batch,not consumed)]=(r.quantity,r.value)
    actual={}
    for r in inventory_rows(node):
        name=txt(r,'STOCKITEMNAME');direction=txt(r,'ISDEEMEDPOSITIVE').casefold()=='yes'
        q,u=quantity(txt(r,'ACTUALQTY'))
        batches=r.findall('BATCHALLOCATIONS.LIST')
        if len(batches)!=1:return False
        b=batches[0];bq,bu=quantity(txt(b,'ACTUALQTY'))
        if abs(bq)!=abs(q) or bu!=u or abs(money(txt(b,'AMOUNT')))!=abs(money(txt(r,'AMOUNT'))):return False
        key=(name,u,txt(b,'GODOWNNAME'),txt(b,'BATCHNAME') or 'Primary Batch',direction)
        if key in actual:return False
        expected=next((r for r in plan.inputs+plan.outputs if (r.name,r.unit.casefold(),r.godown,r.batch)==key[:4]),None)
        if expected:
            def native_day(value):
                for pattern in ('%Y%m%d','%Y-%m-%d','%d-%b-%Y','%d-%m-%Y'):
                    try:return datetime.strptime(value,pattern).date()
                    except ValueError:pass
                return None
            if expected.manufactured_on and native_day(txt(b,'MFDON'))!=expected.manufactured_on:return False
            if expected.expires_on and native_day(txt(b,'EXPIRYPERIOD'))!=expected.expires_on:return False
        actual[key]=(abs(q),abs(money(txt(r,'AMOUNT'))))
    return identity(node)==remote_id and active(node) and txt(node,'DATE')==plan.day.strftime('%Y%m%d') and txt(node,'VOUCHERTYPENAME')=='Stock Journal' and txt(node,'REFERENCE')==plan.reference and wanted==actual

async def preflight(db,client,doc,plan):
    from app.services.accounting_pipeline import verify_company_identity,verify_source_quality
    if client.period_locked_until and plan.day<=client.period_locked_until:raise HTTPException(409,'The inventory period is locked')
    if doc.status in ('uploaded','processing','failed','archived'):raise HTTPException(409,'An active extracted work order is required')
    data=doc.extracted_data or {}
    if str(data.get('document_date'))!=str(plan.day) or str(data.get('document_number'))!=plan.reference:
        raise HTTPException(422,'Work-order reference and date must match the reviewed source')
    await verify_source_quality(db,doc)
    await verify_company_identity(client,plan.day)
    gw=TallyGateway(client,client.tally_company,plan.day,plan.day)
    catalog=await gw.inventory_masters({r.name for r in plan.inputs+plan.outputs})
    if catalog.get('master_warnings'):raise HTTPException(409,'Refresh a complete inventory catalog before approving stock transformations')
    masters={r['name']:r for r in catalog['stock_items']}
    source=str(data.get('source_text') or '').casefold()
    for r in plan.inputs+plan.outputs:
        if r.name.casefold() not in source:raise HTTPException(422,'Review every consumed/produced item against the retained work order')
        if r.name not in masters or masters[r.name]['unit']!=r.unit or r.godown not in catalog['godowns']:
            raise HTTPException(422,'Verify every exact item, base unit and warehouse before approving the work order')
        if r.manufactured_on or r.expires_on:
            if not masters[r.name].get('batchwise') or not r.batch or r.batch=='Primary Batch':
                raise HTTPException(422,'Manufacture/expiry dates require an explicitly batch-managed item and lot')
        if not masters[r.name].get('batchwise') and r.batch!='Primary Batch':raise HTTPException(422,'A non-batch item cannot use a named lot')
    availability=[dict(voucher_type='Delivery Note',number=plan.reference,details={'date':str(plan.day)},items=[dict(name=r.name,per=r.unit,quantity=str(r.quantity),godown=r.godown,batch=r.batch) for r in plan.inputs])]
    issues=await gw.availability_issues(availability)
    if issues:raise HTTPException(422,'; '.join(i['message'] for i in issues))
    return gw

async def process(db,work,user):
    operation=(await db.execute(select(TallySetupJob).where(TallySetupJob.id==work.target_id,
        TallySetupJob.tenant_id==work.tenant_id,TallySetupJob.client_id==work.client_id).with_for_update())).scalar_one_or_none()
    if not operation or operation.payload.get('kind')!='inventory_transformation' or (user.role!='ca_admin' or user.tenant_id!=work.tenant_id):raise HTTPException(403,'Reviewed inventory approval is unavailable')
    payload=operation.payload
    if payload['actor_id']!=user.id or fingerprint(payload)!=operation.request_key or work.approved_fingerprint!=operation.request_key:
        raise HTTPException(409,'Inventory approval changed')
    client=await db.get(Client,operation.client_id);doc=await db.get(Document,payload['document_id'])
    if not client or client.tenant_id!=work.tenant_id or not client.is_active or not doc or doc.client_id!=client.id or doc.tenant_id!=user.tenant_id or source_hash(doc)!=payload['source_hash'] or client.tally_setup.get('company_guid')!=operation.company_guid:
        raise HTTPException(409,'Work order or verified company changed after approval')
    plan=TransformationPlan.model_validate(payload['plan'])
    gw=TallyGateway(client,client.tally_company,plan.day,plan.day)
    async with company_post_lock(client,client.tally_company):
        from app.services.accounting_pipeline import verify_company_identity
        await verify_company_identity(client,plan.day)
        native=await gw.find(operation.id,plan.reference,'Stock Journal')
        if native is not None:
            if not verify_node(native,operation.id,plan):raise HTTPException(409,'Native work-order movement differs from approval; no further import was sent')
        else:
            if operation.state!='approved':raise HTTPException(409,'A prior inventory import is uncertain; reconcile its native identity before any new write')
            gw=await preflight(db,client,doc,plan)
            operation.state='writing';operation.progress={'started_at':datetime.utcnow().isoformat()}
            await db.commit()
            from app.services.posting_controls import intent
            with intent("inventory", operation.id, user.id, operation.request_key):
                await gw.write(build_xml(client.tally_company,operation.id,plan))
            native=await gw.find(operation.id,plan.reference,'Stock Journal')
            if native is None or not verify_node(native,operation.id,plan):raise HTTPException(409,'Inventory import awaits matching native readback; no repeat create is permitted')
        operation.state='verified';operation.progress={'verified':True,'native_id':txt(native,'MASTERID'),'verified_at':datetime.utcnow().isoformat()}
        from app.services.audit_service import log
        await log(db,'document',doc.id,'inventory_transformation_verified',tenant_id=client.tenant_id,client_id=client.id,actor=user.email,details={'operation_id':operation.id,**operation.progress})
        await db.commit()
        return {'state':'done','verified':True,'native_id':operation.progress['native_id']}
