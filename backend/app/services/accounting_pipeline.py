"""One company-scoped preparation path for interactive and batch review."""
import hashlib
import json
from datetime import datetime
from decimal import Decimal,InvalidOperation,ROUND_HALF_UP
from fastapi import HTTPException
from sqlalchemy import select,func
from app.models.document import Document
from app.models.voucher import Voucher
from app.models.client import Client
from app.models.accounting_work import AccountingReview
from app.models.audit_log import AuditLog
from app.services.party_resolution import classify_invoice_direction
from app.services.credit_note_reference import normalize_credit_reference
from app.services.trading_details import validate_note_direction
from app.services.document_classification import classify_named_supporting_document

SUPPORTING={'delivery_note','receipt_note','grn','purchase_order','supplier_return_note','customer_return_note','supporting_file'}
POSTED={'posted_to_tally','synced_to_tally'}

def amount_value(value):
    try:
        result=Decimal(str(value))
        if not result.is_finite(): raise ValueError('Non-finite amount')
        return result
    except (InvalidOperation,ValueError,TypeError):
        raise HTTPException(422,'Review an invalid amount in the source or proposed entry')

async def verify_company_identity(client,day):
    from app.services.linked_tally import TallyGateway
    bound=(client.tally_setup or {}).get('company_guid')
    if not bound or not client.tally_company: raise HTTPException(422,'Verify this company connection before posting')
    gateway=TallyGateway(client,client.tally_company,day,day)
    company=await gateway.object('Company',client.tally_company,['Name','GUID','BooksFrom'])
    if company.findtext('GUID')!=bound:
        raise HTTPException(409,'The connected Tally company identity changed. Review the company connection.')
    return company

def company_item_aliases(client):
    return ((client.tally_inventory_mappings or {}).get((client.tally_setup or {}).get('company_guid'),{})
        .get('stock_items',{}))

async def verify_source_quality(db,doc):
    data=doc.extracted_data or {}
    coverage=data.get('extraction_coverage')
    if coverage and (not coverage.get('complete') or coverage.get('processed_pages')!=coverage.get('total_pages')):
        raise HTTPException(422,'Extraction did not cover every page. Re-extract the complete document before review.')
    if data.get('source_evidence_review'): raise HTTPException(422,data['source_evidence_review'])
    if data.get('trn_review'): raise HTTPException(422,'Review the supporting document TRN before using its evidence')
    score=float(doc.confidence_score or 0)
    if score>1: score=score/100 if score<=100 else 0
    intelligence = data.get("intelligence") or {}
    if intelligence.get("blocked"):
        raise HTTPException(422, "Check multiple invoice references and split separate invoices before posting.")
    if score<.85 or intelligence.get("issues"):
        reviewed=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id,
            AccountingReview.tenant_id==doc.tenant_id))).scalar_one_or_none()
        if not reviewed or reviewed.confirmed_source_hash!=source_fingerprint(doc):
            from app.services.decision_engine import field_review
            why, fields = field_review(data)
            detail = (" Check " + ", ".join(fields) + ".") if fields else ""
            raise HTTPException(422,'The extracted document needs a field review before batch approval. '+why+detail)

async def verify_supporting_quality(db,doc,v):
    import re
    refs={str(note.get('delivery_note_no') or note.get('receipt_note_no') or '').strip().casefold()
        for note in (v.delivery_notes or [])+(v.receipt_notes or [])}
    refs.update(match.casefold() for match in re.findall(r'\bPhysical\s+return\s+reference\s*[:#]?\s*([A-Z0-9][A-Z0-9/_-]*\d[A-Z0-9/_-]*)',
        (doc.extracted_data or {}).get('source_text') or '',re.I))
    refs.discard('')
    if not refs: return
    sources=(await db.execute(select(Document).where(Document.tenant_id==doc.tenant_id,Document.client_id==doc.client_id,
        Document.id!=doc.id,Document.status.notin_(['archived','uploaded','processing','failed'])))).scalars().all()
    found=set()
    for source in sources:
        data=source.extracted_data or {}
        names={str(data.get(key) or '').strip().casefold() for key in ('document_number','invoice_number','delivery_note_number','receipt_note_number')}
        if names & refs:
            found.update(names & refs)
            try: await verify_source_quality(db,source)
            except HTTPException as exc:
                raise HTTPException(422,f'Review supporting document {source.file_name}: {exc.detail}')
            if v.voucher_type in ('Sales','Purchase','Credit Note','Debit Note'):
                from app.services.party_resolution import TRN_RE,digits
                parent=doc.extracted_data or {}
                party_trn=digits(parent.get('buyer_trn' if v.voucher_type in ('Sales','Credit Note') else 'vendor_trn'))
                company=(await db.execute(select(Client).where(Client.id==doc.client_id,
                    Client.tenant_id==doc.tenant_id))).scalar_one()
                own_trn=digits(company.trn)
                printed=set(TRN_RE.findall(data.get('source_text') or ''))
                others=printed-{own_trn}
                if (party_trn and others and party_trn not in others) or (len(printed)>1 and own_trn and own_trn not in printed):
                    raise HTTPException(422,f'Supporting document {source.file_name} identifies a different company or counterparty. Review the source link.')
    if found!=refs: raise HTTPException(422,'Upload the missing supporting documents before approving this proposal')

def _resolve_source_locations(details, catalog, client):
    from app.services.linked_tally import resolve_inventory_mappings
    guid = catalog['company_guid']
    return resolve_inventory_mappings(details, catalog, (client.tally_inventory_mappings or {}).get(guid, {}),
        default_missing_godown=bool(guid and guid == (client.tally_setup or {}).get('company_guid')))


async def verify_supporting_snapshot(db,source,v,client):
    """Late or changed evidence must not silently change an approved stock plan."""
    if v.logistics_mode!='linked_notes' or v.voucher_type not in ('Sales','Purchase') or v.tally_linked_posting: return
    from app.services.delivery_allocation import allocate_delivery_notes
    from app.services.linked_tally import TallyGateway
    from app.api.v1.vouchers import _trading_details
    from app.services.trading_details import TradingDetails
    notes,ready,reason=await allocate_delivery_notes(db,source,source.extracted_data or {},v.stock_items or [],
        purchase=v.voucher_type=='Purchase',item_aliases=company_item_aliases(client))
    if not ready: raise HTTPException(422,reason)
    saved=_trading_details(v); payload=saved.model_dump(mode='json')
    payload['receipt_notes' if v.voucher_type=='Purchase' else 'delivery_notes']=notes
    proposed=TradingDetails.model_validate(payload)
    catalog=await TallyGateway(client,client.tally_company,v.voucher_date,v.voucher_date).inventory_masters({s.name for s in saved.stock_items})
    # Reconstruct the same proposal for comparison only. Never mutate the approved snapshot.
    proposed,_,_=_resolve_source_locations(proposed,catalog,client)
    if proposed.model_dump(mode='json')!=saved.model_dump(mode='json'):
        raise HTTPException(409,'Supporting documents changed after approval. Withdraw approval and review the refreshed proposal.')

def source_fingerprint(doc):
    return hashlib.sha256(json.dumps({'data':doc.extracted_data,'corrections':doc.corrections,
        'side':doc.declared_side,'file_hash':doc.content_hash},sort_keys=True,default=str).encode()).hexdigest()

def proposal_fingerprint(doc,voucher,client,*,for_posting=False):
    fields=('voucher_type','voucher_date','party_name','party_address','amount','tax_amount','currency',
            'ledger_entries','stock_items','reference_invoice','bill_ref','invoice_subtype',
            'logistics_mode','delivery_notes','receipt_notes','narration','updated_at')
    values={key:getattr(voucher,key,None) for key in fields}
    for key in ('amount','tax_amount'):
        values[key]=str(Decimal(str(values[key] or 0)).quantize(Decimal('.01')))
    values['accounting_context']=getattr(voucher,'accounting_context',None)
    payload={'voucher':values,
             'source':doc.extracted_data,'corrections':doc.corrections,'side':doc.declared_side,
             'accounting_review':getattr(doc,'accounting_review',None),
             'company':client.id,'guid':(client.tally_setup or {}).get('company_guid'),
             'connection':[client.tally_company,client.connector_id,client.tally_host,client.tally_port,client.trn],
             'mappings':client.tally_inventory_mappings,'period':client.period_locked_until}
    if for_posting:
        values.pop('updated_at',None)
        # Unrelated newly learned aliases must not invalidate resolved approved
        # entries. The posting path independently checks the current period lock.
        payload.pop('mappings'); payload.pop('period')
        payload['approved_entries']=(voucher.ledger_entries if voucher.status in ('draft','pending_approval')
            else voucher.approved_entries or voucher.ledger_entries)
    return hashlib.sha256(json.dumps(payload,sort_keys=True,default=str).encode()).hexdigest()

def issue_state(message):
    text=str(message).casefold()
    waiting=('upload ','source delivery notes are missing','no extracted delivery note','supporting return note',
             'verified original invoice','original purchase invoice','original sales invoice',
             'to be posted and verified in tally')
    return 'waiting_for_documents' if any(term in text for term in waiting) else 'needs_attention'

def source_kind(data):
    import re
    from app.services.bookkeeping_policy import nonfinancial_heading
    if nonfinancial_heading(data): return 'supporting_file'
    source=data.get('source_text') or ''
    for heading,kind in ((r'Supplier(?: goods)? return note','supplier_return_note'),
                         (r'Customer(?: goods)? return note','customer_return_note')):
        if re.search(r'^\s*'+heading+r'\s*$',source,re.I|re.M): return kind
    return str(data.get('document_type') or '').lower().replace(' ','_')

async def check_return_original(db, v):
    """Its original invoice brings a return's batch into Tally, so that must post first."""
    if v.voucher_type not in ('Credit Note','Debit Note') or not v.reference_invoice:
        return
    kind='Sales' if v.voucher_type=='Credit Note' else 'Purchase'
    rows=(await db.execute(select(Voucher).where(Voucher.tenant_id==v.tenant_id,Voucher.client_id==v.client_id,
        Voucher.voucher_type==kind,func.lower(Voucher.bill_ref)==str(v.reference_invoice).strip().casefold(),
        func.lower(Voucher.party_name)==str(v.party_name or '').strip().casefold(),
        Voucher.status.notin_(['rejected','voided','cancelled_in_tally'])))).scalars().all()
    if len(rows)!=1 or (rows[0].status in POSTED and rows[0].tally_verified_at):
        return  # The existing return checks handle a missing, repeated or verified original.
    raise waiting_for_posting([rows[0].bill_ref],'return')


def waiting_for_posting(refs, kind):
    names=', '.join(sorted({str(r) for r in refs}))
    error=HTTPException(422,f'Waiting for {names} to be posted and verified in Tally. '
                            f'This {kind} is checked again automatically.')
    error.review_issues=[dict(code='posting_dependency',category='workflow_review',message=error.detail,
                              fields=['reference_invoice_number'],subject=names)]
    return error


async def purchases_to_post(db, v):
    """Unposted purchases of this sale's items, dated no later than the sale."""
    names={str(row.get('name') or '').casefold() for row in v.stock_items or []}
    rows=(await db.execute(select(Voucher).where(Voucher.tenant_id==v.tenant_id,Voucher.client_id==v.client_id,
        Voucher.voucher_type=='Purchase',Voucher.voucher_date<=v.voucher_date,Voucher.tally_verified_at.is_(None),
        Voucher.status.notin_(['rejected','voided','cancelled_in_tally'])))).scalars().all()
    return [p.bill_ref or p.id for p in rows
            if names & {str(row.get('name') or '').casefold() for row in p.stock_items or []}]


async def link_printed_settlement(db, doc, v, client, user):
    """Link an untouched draft to the one invoice printed on its receipt or payment."""
    from app.services.audit_service import log
    from app.services.bookkeeping_policy import settlement_reference
    from app.services.settlement_narration import corrected_draft_narration
    entries=v.ledger_entries or []
    if v.bill_ref or doc.corrections or any(e.get('bill_ref') for e in entries):
        return
    data=settlement_reference(doc.extracted_data or {})
    ref=str(data.get('settles_invoice_number') or '').strip()
    from app.services.bookkeeping_policy import capital_receipt
    if not ref and not data.get('settlement_reference_review') and not capital_receipt(data):
        # No familiar wording. Look for a bill this company already knows, and prove that it fits.
        from app.services.document_links import known_settlement
        ref=await known_settlement(db,doc,v,client) or ''
        if ref: data={**data,'settles_invoice_number':ref,'settlement_reference_source':'known bill number printed on the document'}
    rows=[i for i,e in enumerate(entries) if e.get('is_debit') is (v.voucher_type=='Payment')]
    if not ref or data.get('settlement_reference_review') or len(rows)!=1:
        return
    review=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id,
        AccountingReview.tenant_id==client.tenant_id))).scalar_one_or_none()
    history=(await db.execute(select(AuditLog.action).filter_by(entity_type='voucher',entity_id=v.id,
        client_id=client.id))).scalars().all()
    if (review and (review.reviewed_at or review.reviewed_by or review.reviewed_fingerprint)
            or not set(history)<={'created_from_document','settlement_party_corrected'}):
        return
    doc.extracted_data=data
    v.bill_ref=ref
    v.ledger_entries=[{**e,'bill_ref':ref} if i==rows[0] else e for i,e in enumerate(entries)]
    v.narration=corrected_draft_narration(v,data) or v.narration
    await log(db,'voucher',v.id,'settlement_linked',client_id=client.id,tenant_id=client.tenant_id,actor=user.email,
              details=dict(invoice=ref,source=data.get('settlement_reference_source')))


async def check_settlement_link(db, doc, v, client):
    """A receipt or payment that names an invoice must not be offered as an on-account entry."""
    import re
    from app.services.bookkeeping_policy import printed_settlements
    data=doc.extracted_data or {}
    if (v.voucher_type not in ('Receipt','Payment') or data.get('document_type') not in ('receipt','payment_voucher')
            or v.accounting_context or 'settles_invoice_number' in (doc.corrections or {})
            or any(e.get('bill_ref') for e in v.approved_entries or v.ledger_entries or [] if isinstance(e,dict))):
        return
    text=str(data.get('source_text') or '')
    named=printed_settlements(data)
    from app.services.bookkeeping_policy import capital_receipt
    if capital_receipt(data): return
    if text and not named:
        # Any wording: a known bill of this party, or a number shaped like one that is not uploaded.
        from app.services.document_links import printed_bills, unexplained
        named=sorted(await printed_bills(db,doc,v,client)) or unexplained(data)
    if named:
        message=(f"This {'receipt' if v.voucher_type=='Receipt' else 'payment'} names {', '.join(named[:4])} but is not linked to it. "
                 "Confirm the settled invoice on the document.")
        error=HTTPException(422,message)
        error.review_issues=[dict(code='settlement_unlinked',category='accounting_decision',message=message,
                                  fields=['settles_invoice_number'])]
        raise error


async def refresh_settlement(db, doc, v, client, user):
    """Correct machine-set party and refund details on an unsubmitted receipt or payment."""
    from app.api.v1.documents import SETTLEMENT_SIDES, settlement_party
    from app.services.audit_service import log
    from app.services.linked_tally import inventory_key
    if v.status!='draft' or v.approved_at or v.tally_linked_posting or v.voucher_type not in ('Receipt','Payment') \
            or doc.declared_side not in SETTLEMENT_SIDES or v.accounting_context:
        return
    await link_printed_settlement(db,doc,v,client,user)
    entries=v.ledger_entries or []
    billed=[e for e in entries if e.get('bill_ref')]
    if len(billed)!=1:
        return
    audit=dict(client_id=client.id,tenant_id=client.tenant_id,actor=user.email)
    own={inventory_key(client.name),inventory_key(client.tally_company)}
    if inventory_key(v.party_name) in own:
        name,address=settlement_party(doc,client)
        if inventory_key(name) not in own and inventory_key(billed[0].get('ledger_name'))==inventory_key(name):
            await log(db,'voucher',v.id,'settlement_party_corrected',details=dict(previous=v.party_name,current=name),**audit)
            v.party_name,v.party_address=name,address
    if inventory_key(billed[0].get('ledger_name'))!=inventory_key(v.party_name):
        return
    # A refund names the credit note. Tally holds that credit on the original invoice.
    kind='Credit Note' if v.voucher_type=='Payment' else 'Debit Note'
    ref=str(billed[0]['bill_ref']).strip()
    credits=(await db.execute(select(Voucher).where(Voucher.tenant_id==client.tenant_id,Voucher.client_id==client.id,
        Voucher.voucher_type==kind,func.lower(Voucher.bill_ref)==ref.casefold(),
        func.lower(Voucher.party_name)==str(v.party_name or '').strip().casefold(),
        Voucher.status.notin_(['rejected','voided','cancelled_in_tally'])))).scalars().all()
    if len(credits)!=1:
        return
    credit=credits[0]
    if credit.status not in POSTED or not credit.tally_verified_at:
        await db.commit()
        raise waiting_for_posting([credit.bill_ref],'refund')
    if credit.reference_invoice:
        v.ledger_entries=[{**e,'bill_ref':credit.reference_invoice} if e.get('bill_ref') else e for e in entries]
        v.bill_ref=credit.reference_invoice
        await log(db,'voucher',v.id,'refund_allocated',details=dict(credit=credit.bill_ref,invoice=credit.reference_invoice),**audit)


REVIEWABLE = ('ready_for_review', 'awaiting_purchase')


async def set_review(db,doc,state,issues=None,voucher=None,client=None,*,stock_snapshot=None):
    row=(await db.execute(select(AccountingReview).where(AccountingReview.document_id==doc.id).with_for_update())).scalar_one_or_none()
    if not row:
        row=AccountingReview(document_id=doc.id,tenant_id=doc.tenant_id,client_id=doc.client_id)
        db.add(row)
    row.state=state; row.issues=issues or []; row.updated_at=datetime.utcnow()
    row.client_id=doc.client_id
    row.voucher_id=voucher.id if voucher else None if state=='supporting_document' else row.voucher_id
    row.stock_snapshot=stock_snapshot
    row.fingerprint=proposal_fingerprint(doc,voucher,client) if state in REVIEWABLE and voucher and client else None
    await db.commit()
    return row

async def validate_proposal(db,doc,v,client,*,live=True,stock_snapshot=None):
    """Run readiness without approving or writing Tally masters."""
    from app.services.tally_workspaces import check_shared_source
    from app.services.autonomous_setup import check_document_policy
    await check_document_policy(db,client,doc)
    await check_shared_source(db, doc)
    from app.api.v1.vouchers import _trading_details,_check_credit_note_reference,_check_bank_statement_match
    if not client.tally_company or not (client.tally_setup or {}).get('company_guid'):
        raise HTTPException(422,'Verify the Tally company setup before review')
    if client.period_locked_until and v.voucher_date<=client.period_locked_until:
        raise HTTPException(409,'The accounting period is locked')
    if str(v.currency or 'AED').upper()!='AED':
        raise HTTPException(422,'Foreign currency requires reviewed exchange-rate support before posting')
    entries=v.ledger_entries or []
    if not entries or any(not str(e.get('ledger_name') or '').strip() or not isinstance(e.get('is_debit'),bool)
        or not Decimal(str(e.get('amount') or 0)).is_finite() or Decimal(str(e.get('amount') or 0))<=0 for e in entries):
        raise HTTPException(422,'Every proposed ledger needs a name and positive amount')
    dr=sum(Decimal(str(e['amount'])) for e in entries if e.get('is_debit'))
    cr=sum(Decimal(str(e['amount'])) for e in entries if not e.get('is_debit'))
    context=getattr(v,'accounting_context',None)
    expected_debit=Decimal(str(context['debit_total'])) if context else Decimal(str(v.amount))
    if not dr.is_finite() or not cr.is_finite() or abs(dr-cr)>Decimal('.005') or abs(dr-expected_debit)>Decimal('.01'):
        raise HTTPException(422,'The proposed entries do not reconcile to the document total')
    data=doc.extracted_data or {}
    if context:
        from app.services.extended_accounting import reviewed_terms,prepare_source,same_terms
        terms=reviewed_terms(doc,client)
        if not terms or not same_terms(context.get('terms'),terms) or entries!=context.get('expected_entries'):
            raise HTTPException(409,'The extended accounting proposal changed. Review its source terms again.')
        data,_=prepare_source(data,terms)
    from app.services.bookkeeping_policy import review_reason, invoice_amounts
    source_issue = review_reason(data)
    if source_issue: raise HTTPException(422, source_issue)
    source_date=data.get('document_date') or data.get('invoice_date')
    if not source_date or str(v.voucher_date)!=str(source_date):
        raise HTTPException(422,'The proposed date must match a reviewed source document date')
    if data.get('total_amount') is not None and abs(amount_value(data['total_amount'])-amount_value(v.amount))>Decimal('.01'):
        raise HTTPException(422,'The proposed total differs from the source document')
    if data.get('vat_amount') is not None and abs(amount_value(data['vat_amount'])-amount_value(v.tax_amount or 0))>Decimal('.01'):
        raise HTTPException(422,'The proposed VAT differs from the source document')
    if data.get('source_evidence_review'): raise HTTPException(422,data['source_evidence_review'])
    if data.get('invoice_direction_review') or data.get('credit_reference_review') or data.get('trn_review'):
        raise HTTPException(422,'Review the document identity or original invoice reference')
    await verify_source_quality(db,doc)
    await verify_supporting_quality(db,doc,v)
    if v.voucher_type in ('Sales','Purchase','Credit Note','Debit Note'):
        reference=str(data.get('document_number') or data.get('invoice_number') or '').strip()
        if not reference or str(v.bill_ref or '').strip()!=reference:
            raise HTTPException(422,'Review the document number and the proposed voucher reference')
        direction=classify_invoice_direction(data,client.trn,client.tally_company or client.name)
        expected={'supplier_invoice':'Purchase','our_sales_invoice':'Sales','supplier_credit_note':'Debit Note','our_credit_note':'Credit Note'}
        side=direction.get('verified_declared_side')
        if not side or direction.get('invoice_direction_review') or expected.get(side)!=v.voucher_type:
            raise HTTPException(422,'The source company role or voucher direction needs review. Correct and prepare the source again.')
        from app.services.linked_tally import inventory_key
        party=direction.get('vendor_name' if side in ('supplier_invoice','supplier_credit_note') else 'buyer_name')
        if inventory_key(party)!=inventory_key(v.party_name):
            raise HTTPException(422,'The proposed party differs from the source counterparty. Correct and prepare the source again.')
        details=_trading_details(v); validate_note_direction(details,v.voucher_type)
        try:
            prepared_source = invoice_amounts(data)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        lines=[line for line in prepared_source.get('line_items') or [] if isinstance(line,dict)]
        self_accounted=context and context.get('tax_treatment') in ('reverse_charge_services','import_goods')
        if not self_accounted and lines and all(line.get('amount') is not None and line.get('vat_rate') is not None for line in lines):
            rates=[amount_value(line['vat_rate']) for line in lines]
            if any(rate<0 or rate>100 for rate in rates): raise HTTPException(422,'Review an invalid source VAT rate')
            expected_vat=sum((amount_value(line['amount'])*rate/100).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
                for line,rate in zip(lines,rates))
            # Allow one cent rounding per source line, capped at ten cents.
            if abs(expected_vat-amount_value(v.tax_amount or 0))>min(Decimal('.10'),Decimal('.01')*len(lines)):
                raise HTTPException(422,'Source line VAT rates do not reconcile to the VAT total')
        if Decimal(str(v.tax_amount or 0))<0 or Decimal(str(v.tax_amount or 0))>Decimal(str(v.amount)):
            raise HTTPException(422,'VAT must be between zero and the document total')
        if data.get('subtotal') is not None and abs(Decimal(str(data['subtotal']))-Decimal(str(data.get('discount_amount') or 0))+Decimal(str(v.tax_amount or 0))-Decimal(str(v.amount)))>Decimal('.01'):
            raise HTTPException(422,'Net amount plus VAT differs from the invoice total')
        if details.stock_items and sum(s.amount for s in details.stock_items)+Decimal(str(v.tax_amount or 0))-Decimal(str(v.amount))>Decimal('.01'):
            raise HTTPException(422,'Stock values plus VAT exceed the invoice total')
        if details.stock_items:
            from app.services.trading_details import stock_ledger_remainders
            try:
                stock_ledger_remainders(entries, details.stock_items, v.voucher_type)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if live:
            if details.stock_items:
                await check_return_original(db,v)
                from app.services.linked_tally import TallyGateway,resolve_inventory_mappings
                gateway=TallyGateway(client,client.tally_company,v.voucher_date,v.voucher_date)
                catalog=await gateway.inventory_masters({s.name for s in details.stock_items})
                resolved,_,_=resolve_inventory_mappings(details,catalog,(client.tally_inventory_mappings or {}).get(catalog['company_guid'],{}))
                if resolved.model_dump(mode='json')!=_trading_details(v).model_dump(mode='json'):
                    raise HTTPException(422,'The company inventory mappings changed. Refresh preparation before review.')
                details=resolved
                if details.logistics_mode=='linked_notes':
                    from app.services.trading_details import linked_note_plan
                    plan=linked_note_plan(v.id,details)
                    if stock_snapshot is not None and v.voucher_type=='Sales':
                        result=await gateway.readiness(plan,catalog,availability=True,stock_snapshot=stock_snapshot)
                    else:
                        result=await gateway.readiness(plan,catalog,availability=True)
                    if not result['ready'] and not (stock_snapshot and result['issues'] and
                            all(i['code']=='insufficient_stock' for i in result['issues'])):
                        raise HTTPException(422,result['reason'])
                else:
                    masters={s['name']:s for s in catalog['stock_items']}
                    for item in details.stock_items:
                        if item.name not in masters or item.per!=masters[item.name]['unit']:
                            raise HTTPException(422,'Review stock item and unit mapping in the company catalog')
                        # Tally keeps an item without batches in its own Primary Batch.
                        plain=not masters[item.name].get('batchwise') and item.batch=='Primary Batch'
                        if v.voucher_type in ('Credit Note','Debit Note') and (item.godown not in catalog['godowns'] or
                            not plain and item.batch not in catalog['batches'].get(item.name,[])):
                            raise HTTPException(422,'Review the return warehouse and batch')
                    if v.voucher_type == 'Sales':
                        from app.services.linked_tally import verify_direct_stock, InsufficientStock, LinkedPostingError
                        try:
                            await verify_direct_stock(client, v, details, catalog)
                        except InsufficientStock as exc:
                            refs=await purchases_to_post(db,v)
                            if refs: raise waiting_for_posting(refs,'sale') from exc
                            raise HTTPException(422, str(exc)) from exc
                        except LinkedPostingError as exc:
                            raise HTTPException(422, str(exc)) from exc
    if live:
        company=await verify_company_identity(client,v.voucher_date)
        from app.services.native_duplicates import find_native_duplicates
        if await find_native_duplicates(client,v,company):
            raise HTTPException(409,'Tally already contains this reference for the same party and entry type. Review the existing entry before creating another posting.')
        from app.services.company_setup import accounting_issues
        issues=await accounting_issues(db,client,v,party_preflight=True)
        blockers=[i['message'] for i in issues if not i.get('automatic')]
        if blockers:
            error=HTTPException(422,'; '.join(blockers))
            error.review_issues=[dict(code=i['code'],message=i['message'],category='tally_setup',
                                      fields=i.get('fields',[]),subject=i.get('subject'))
                                 for i in issues if not i.get('automatic')]
            raise error
    for check in (_check_credit_note_reference,_check_bank_statement_match):
        message=await check(db,v)
        if message: raise HTTPException(422,message)
    from app.services.bill_ledger import validate_settlement
    if v.voucher_type in ("Credit Note","Debit Note") and v.stock_items:
        from app.services.return_stock import prepare_return_stock
        from app.services.trading_details import normalize_stock_items as return_lines
        stock = return_lines(v.stock_items,v.voucher_type)
        if await prepare_return_stock(db,doc,stock,v.voucher_type) != stock:
            raise HTTPException(422,"Return stock changed. Review the original posting and return note.")
    await check_settlement_link(db,doc,v,client)
    await validate_settlement(db,client,v)
    # Reference duplicates are company + party + voucher kind scoped.
    if v.bill_ref and v.voucher_type in ('Sales','Purchase','Credit Note','Debit Note'):
        other=(await db.execute(select(Voucher.id).where(Voucher.tenant_id==v.tenant_id,
            Voucher.client_id==v.client_id,Voucher.id!=v.id,Voucher.voucher_type==v.voucher_type,
            func.lower(Voucher.bill_ref)==str(v.bill_ref).casefold(),func.lower(Voucher.party_name)==str(v.party_name or '').lower(),
            Voucher.status.notin_(['rejected','voided','cancelled_in_tally'])))).first()
        if other: raise HTTPException(409,'Another active voucher uses this document reference and party')

async def _prepare_review(db, doc, v, client, user):
    from app.services.stock_sequence import purchase_dependencies, pending_receipts
    snapshot = []
    await validate_proposal(db, doc, v, client, stock_snapshot=snapshot)
    if snapshot:
        try:
            purchase_dependencies([], {v.id: snapshot})
        except HTTPException:
            purchases = await pending_receipts(db, client)
            try:
                needed = purchase_dependencies(purchases, {v.id: snapshot})[v.id]
            except HTTPException as exc:
                return await set_review(db, doc, 'needs_attention',
                    [{'code':'stock_shortfall','category':'inventory_decision','message': exc.detail}], v, client, stock_snapshot=snapshot)
            refs = sorted(p.bill_ref or p.id for p in purchases if p.id in needed)
            return await set_review(db, doc, 'awaiting_purchase', [{
                'message': 'Include these purchases in the batch: ' + ', '.join(refs),
                'code':'purchase_dependency','category':'inventory_decision','purchase_documents': [p.document_id for p in purchases if p.id in needed],
            }], v, client, stock_snapshot=snapshot)
    if v.voucher_type == 'Purchase' and v.logistics_mode == 'linked_notes':
        # Sales can finish preparation before their receipt drafts. Recheck
        # stock-only failures without reopening approvals or other exceptions.
        from app.services.accounting_jobs import enqueue
        from uuid import uuid4
        blocked = (await db.execute(select(AccountingReview).where(
            AccountingReview.tenant_id == client.tenant_id, AccountingReview.client_id == client.id,
            AccountingReview.state == 'needs_attention'))).scalars().all()
        for row in blocked:
            if row.stock_snapshot:
                await enqueue(db, tenant_id=client.tenant_id, client_id=client.id, actor_id=user.id,
                    action='prepare', target_id=row.document_id, request_key=f'stock:{row.document_id}:{uuid4()}')
    return await set_review(db, doc, 'ready_for_review', voucher=v, client=client, stock_snapshot=snapshot or None)


async def _refresh_nonstock_draft(db, doc, v, client, user):
    """Replace a stale machine draft only when the source identifies one non-stock account."""
    from app.api.v1.documents import prepare_document_voucher
    from app.services.expense_selection import nonstock_account
    from app.services.audit_service import log

    if v.voucher_type != 'Purchase' or v.invoice_subtype != 'item_invoice' or v.stock_items:
        return None
    # Re-read under the same lock order as a manual rebuild.
    scope = dict(tenant_id=client.tenant_id, client_id=client.id)
    doc = (await db.execute(select(Document).filter_by(id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    v = (await db.execute(select(Voucher).filter_by(id=v.id, document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    if (doc.status != 'voucher_created' or doc.declared_side != 'supplier_invoice' or doc.corrections
            or v.status != 'draft' or v.voucher_type != 'Purchase' or v.invoice_subtype != 'item_invoice'
            or v.stock_items or v.receipt_notes or v.delivery_notes or v.approved_entries or v.approved_at
            or v.approved_by or v.tally_linked_posting or v.tally_post_started_at or v.tally_post_attempt_id
            or v.tally_sync_at or v.tally_voucher_id or v.tally_verified_at or v.tally_verification):
        return None
    data = doc.extracted_data or {}
    accounts = {nonstock_account(line) for line in data.get('line_items') or []}
    if len(accounts) != 1 or None in accounts or data.get('default_expense_ledger'):
        return None
    ledger, _ = accounts.pop()
    review = (await db.execute(select(AccountingReview).filter_by(document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if review and (review.reviewed_at or review.reviewed_fingerprint or review.reviewed_by):
        return None
    # Older entry and narration edits recorded client_id but left tenant_id null.
    history = (await db.execute(select(AuditLog.action).filter_by(
        entity_type='voucher', entity_id=v.id, client_id=client.id).where(
        (AuditLog.tenant_id == client.tenant_id) | AuditLog.tenant_id.is_(None)))).scalars().all()
    if history != ['created_from_document']:
        return None

    # No intermediate commit. A missing master, conflicting vendor default or
    # failed validation must leave the original draft active.
    async with db.begin_nested():
        v.status = 'rejected'
        v.rejection_reason = 'Superseded by verified non-stock classification'
        await db.flush()
        result = await prepare_document_voucher(doc.id, db, user)
        replacement = (await db.execute(select(Voucher).filter_by(
            id=result['voucher_id'], document_id=doc.id, **scope))).scalar_one()
        from app.services.source_decisions import equivalent_account
        if (replacement.invoice_subtype != 'accounting_invoice' or replacement.stock_items
                or replacement.voucher_type != 'Purchase' or replacement.amount != v.amount
                or replacement.party_name != v.party_name or replacement.bill_ref != v.bill_ref
                or not any(e.get('is_debit') and (e.get('ledger_name') == ledger or
                           (ledger == "Warehouse Rent" and equivalent_account(e.get("ledger_name")) == equivalent_account(ledger)))
                           for e in replacement.ledger_entries or [])):
            raise HTTPException(422, 'Review the proposed non-stock purchase before replacing this draft.')
        await validate_proposal(db, doc, replacement, client)
        await log(db, 'voucher', v.id, 'draft_reclassified', **scope,
                  details={'replacement_id': replacement.id, 'ledger': ledger})
    return replacement


async def _refresh_service_income_draft(db, doc, v, client, user):
    """Rebuild an untouched machine draft that put service lines in the general sales ledger."""
    from app.services.expense_selection import service_income_ledger
    from app.services.line_classification import line_kind, split_stock_description
    from app.services.trading_details import normalize_stock_items
    from app.api.v1.documents import prepare_document_voucher
    from app.services.audit_service import log

    target = service_income_ledger(client)

    def stale(voucher):
        # Compare the whole journal with the expected ledger, never a similar name.
        return (voucher.voucher_type == 'Sales' and voucher.status == 'draft'
                and not any(e.get('ledger_name') == target for e in voucher.ledger_entries or [] if isinstance(e, dict)))

    if not target or not stale(v):
        return None
    scope = dict(tenant_id=client.tenant_id, client_id=client.id)
    doc = (await db.execute(select(Document).filter_by(id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    v = (await db.execute(select(Voucher).filter_by(id=v.id, document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    if (doc.status != 'voucher_created' or doc.declared_side != 'our_sales_invoice' or doc.corrections
            or doc.accounting_review or not stale(v) or v.approved_entries or v.approved_at or v.approved_by
            or v.tally_linked_posting or v.tally_sync_at or v.tally_voucher_id or v.tally_verified_at
            or v.tally_verification or v.tally_post_started_at or v.tally_post_attempt_id):
        return None
    lines = [split_stock_description(line) for line in (doc.extracted_data or {}).get('line_items') or []
             if isinstance(line, dict)]
    kinds = {line_kind(line) for line in lines}
    if 'service' not in kinds or not kinds <= {'service', 'stock'}:
        return None
    review = (await db.execute(select(AccountingReview).filter_by(document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if review and (review.reviewed_at or review.reviewed_by or review.reviewed_fingerprint):
        return None
    history = (await db.execute(select(AuditLog.action).filter_by(
        entity_type='voucher', entity_id=v.id, client_id=client.id).where(
        (AuditLog.tenant_id == client.tenant_id) | AuditLog.tenant_id.is_(None)))).scalars().all()
    if history != ['created_from_document']:
        return None
    async with db.begin_nested():
        v.status = 'rejected'
        v.rejection_reason = 'Superseded by separate service income'
        await db.flush()
        result = await prepare_document_voucher(doc.id, db, user)
        replacement = (await db.execute(select(Voucher).filter_by(
            id=result['voucher_id'], document_id=doc.id, **scope))).scalar_one()
        def stock(voucher):
            rows = normalize_stock_items(voucher.stock_items, voucher.voucher_type)
            return len(rows), sum(Decimal(str(row['amount'])) for row in rows)
        if (stale(replacement) or replacement.voucher_type != 'Sales' or replacement.amount != v.amount
                or replacement.tax_amount != v.tax_amount or replacement.party_name != v.party_name
                or replacement.bill_ref != v.bill_ref or stock(replacement) != stock(v)):
            raise HTTPException(422, 'Review the service income account before replacing this draft.')
        await log(db, 'voucher', v.id, 'draft_service_income_separated', **scope,
                  details={'replacement_id': replacement.id, 'ledger': target})
    return replacement


async def _refresh_capital_draft(db, doc, v, client, user):
    """Rebuild an untouched machine draft that credited the owner's capital to a party account."""
    from app.services.bookkeeping_policy import capital_receipt
    from app.api.v1.documents import prepare_document_voucher
    from app.services.audit_service import log
    from app.services.source_decisions import equivalent_account

    def stale(voucher, target):
        credits = [e for e in voucher.ledger_entries or [] if isinstance(e, dict) and not e.get('is_debit')]
        return (voucher.voucher_type == 'Receipt' and voucher.status == 'draft'
                and not any(equivalent_account(e.get('ledger_name')) == equivalent_account(target) for e in credits))

    if v.voucher_type != 'Receipt' or doc.declared_side != 'our_receipt_voucher':
        return None
    target = capital_receipt(doc.extracted_data)
    if not target or not stale(v, target):
        return None
    scope = dict(tenant_id=client.tenant_id, client_id=client.id)
    doc = (await db.execute(select(Document).filter_by(id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    v = (await db.execute(select(Voucher).filter_by(id=v.id, document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    if (doc.status != 'voucher_created' or doc.corrections or doc.accounting_review or capital_receipt(doc.extracted_data) != target
            or not stale(v, target) or v.approved_entries or v.approved_at or v.approved_by or v.tally_linked_posting
            or v.tally_sync_at or v.tally_voucher_id or v.tally_verified_at or v.tally_verification
            or v.tally_post_started_at or v.tally_post_attempt_id):
        return None
    review = (await db.execute(select(AccountingReview).filter_by(document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if review and (review.reviewed_at or review.reviewed_by or review.reviewed_fingerprint):
        return None
    history = (await db.execute(select(AuditLog.action).filter_by(
        entity_type='voucher', entity_id=v.id, client_id=client.id).where(
        (AuditLog.tenant_id == client.tenant_id) | AuditLog.tenant_id.is_(None)))).scalars().all()
    if history != ['created_from_document']:
        return None
    async with db.begin_nested():
        v.status = 'rejected'
        v.rejection_reason = 'Superseded by owner capital classification'
        await db.flush()
        result = await prepare_document_voucher(doc.id, db, user)
        replacement = (await db.execute(select(Voucher).filter_by(
            id=result['voucher_id'], document_id=doc.id, **scope))).scalar_one()
        if (stale(replacement, target) or replacement.voucher_type != 'Receipt' or replacement.amount != v.amount
                or replacement.voucher_date != v.voucher_date or replacement.bill_ref != v.bill_ref):
            raise HTTPException(422, 'Review the owner capital account before replacing this draft.')
        await log(db, 'voucher', v.id, 'draft_capital_separated', **scope,
                  details={'replacement_id': replacement.id, 'ledger': target})
    return replacement


async def _refresh_missing_stock_draft(db, doc, v, client, user):
    """Recover legacy machine drafts whose goods were suppressed by a service line.

    Retain the original proposal and never replace reviewed, edited or submitted
    accounting. A failed rebuild rolls back both the replacement and rejection.
    """
    from app.services.line_classification import line_kind, split_stock_description
    from app.api.v1.documents import prepare_document_voucher
    from app.services.audit_service import log
    def needs_rebuild(voucher):
        if not voucher.stock_items:
            return True
        for row in voucher.stock_items:
            if isinstance(row, dict):
                line = {**row, "description": row.get("name")}
                if split_stock_description(line)["description"] != line["description"]:
                    return True
        return False

    if v.voucher_type not in ('Sales', 'Purchase') or not needs_rebuild(v):
        return None
    scope = dict(tenant_id=client.tenant_id, client_id=client.id)
    doc = (await db.execute(select(Document).filter_by(id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    v = (await db.execute(select(Voucher).filter_by(id=v.id, document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    if (doc.status != 'voucher_created' or doc.corrections or v.status != 'draft'
            or not needs_rebuild(v) or v.delivery_notes or v.receipt_notes or v.approved_entries
            or v.approved_at or v.approved_by or v.tally_linked_posting or v.tally_sync_at
            or v.tally_voucher_id or v.tally_verified_at or v.tally_verification
            or v.tally_post_started_at or v.tally_post_attempt_id):
        return None
    if not any(isinstance(line, dict) and line_kind(split_stock_description(line)) == 'stock'
               for line in (doc.extracted_data or {}).get('line_items') or []):
        return None
    review = (await db.execute(select(AccountingReview).filter_by(document_id=doc.id, **scope)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if review and (review.reviewed_at or review.reviewed_by or review.reviewed_fingerprint):
        return None
    history = (await db.execute(select(AuditLog.action).filter_by(
        entity_type='voucher', entity_id=v.id, client_id=client.id).where(
        (AuditLog.tenant_id == client.tenant_id) | AuditLog.tenant_id.is_(None)))).scalars().all()
    if history != ['created_from_document']:
        return None
    async with db.begin_nested():
        v.status = 'rejected'
        v.rejection_reason = 'Superseded by restored source stock lines'
        await db.flush()
        result = await prepare_document_voucher(doc.id, db, user)
        replacement = (await db.execute(select(Voucher).filter_by(
            id=result['voucher_id'], document_id=doc.id, **scope))).scalar_one()
        if (not replacement.stock_items or replacement.voucher_type != v.voucher_type
                or replacement.amount != v.amount or replacement.party_name != v.party_name
                or replacement.bill_ref != v.bill_ref):
            raise HTTPException(422, 'Review the restored stock proposal before replacing this draft.')
        await validate_proposal(db, doc, replacement, client)
        await log(db, 'voucher', v.id, 'draft_stock_restored', **scope,
                  details={'replacement_id': replacement.id})
    return replacement


async def prepare_document(db,doc,user,*,decision=None):
    """Conservative automatic preparation; every exception stays visible in review."""
    from app.api.v1.documents import create_voucher_from_document,_with_corrections
    from app.services.logistics_extraction import normalize_logistics_locations
    if not doc.client_id or doc.status in ('archived','processing','uploaded','failed'): return
    client=(await db.execute(select(Client).where(Client.id==doc.client_id,Client.tenant_id==doc.tenant_id))).scalar_one_or_none()
    if not client: raise HTTPException(404,'Company not found')
    from app.services.autonomous_setup import check_document_policy
    await check_document_policy(db,client,doc)
    if decision:
        from app.services.decision_engine import source_version
        if decision.get("source")!=source_version(doc) or decision.get("holds"):
            raise HTTPException(409,"Recheck changed evidence before preparing a draft.")
        # Capture the locked original before deterministic heading and side normalization.
        decision={**decision,"locked_source":source_version(doc)}
    if (doc.extracted_data or {}).get('document_type')=='manufacturing_work_order':
        from app.models.tally_setup_job import TallySetupJob
        operations=(await db.execute(select(TallySetupJob).where(TallySetupJob.tenant_id==doc.tenant_id,
            TallySetupJob.client_id==doc.client_id).order_by(TallySetupJob.created_at.desc()))).scalars().all()
        operation=next((r for r in operations if r.payload.get('kind')=='inventory_transformation'
            and r.payload.get('document_id')==doc.id and r.state!='cancelled'),None)
        state='posted' if operation and operation.state=='verified' else 'posting' if operation else 'needs_attention'
        message='Verified inventory movement; no separate financial voucher.' if state=='posted' else 'Review manufacturing consumption, output and valuation on the source document.' if not operation else 'Inventory approval awaits matching native readback.'
        return await set_review(db,doc,state,[{'message':message}])
    existing=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,
        Voucher.tenant_id==doc.tenant_id,Voucher.client_id==doc.client_id))).scalars().all()
    active=[v for v in existing if v.status not in ('rejected','cancelled_in_tally')]
    if len(active)>1: raise HTTPException(409,'Multiple active vouchers refer to this source; review duplicate records')
    v=active[0] if active else max(existing,key=lambda v:v.created_at) if existing else None
    if v and v.status=='rejected' and v.rejection_reason in ('Superseded by corrected source','Superseded by reviewed accounting terms') and doc.status=='reviewed': v=None
    if v and v.status=='draft' and not v.tally_linked_posting:
        current_data=normalize_credit_reference(classify_invoice_direction(doc.extracted_data or {},client.trn,client.tally_company or client.name))
        current_kind=source_kind(current_data)
        if current_kind in ('supplier_return_note','customer_return_note'):
            # Older extraction rules could mistake a physical return note for a
            # financial credit note. Retire only the unposted draft; never alter
            # a submitted, approved, or Tally-linked voucher during refresh.
            v.status='rejected'; v.rejection_reason='Reclassified as supporting physical return note'
            v.updated_at=datetime.utcnow(); await db.flush()
            doc.extracted_data=current_data; doc.document_type=current_kind
            v=None
    if v and v.status not in ('draft','pending_approval'):
        return await set_review(db,doc,'posted' if v.status in POSTED and v.tally_verified_at else 'posting' if v.status in
            ('approved','queued_for_tally','posting_to_tally') else 'needs_attention',
            [] if v.status in POSTED and v.tally_verified_at else [{'message':'Posting needs verification' if v.status in POSTED|{'verification_failed'} else v.status}],v,client)
    if not v:
        data=normalize_credit_reference(classify_invoice_direction(doc.extracted_data or {},client.trn,client.tally_company or client.name))
        from app.services.document_classification import classify_source_heading
        data=classify_source_heading(data)
        from app.services.bookkeeping_policy import source_amounts
        data=source_amounts(data)
        from app.services.bookkeeping_policy import settlement_reference
        data=settlement_reference(data)
        data=normalize_logistics_locations(data)
        data=classify_named_supporting_document(doc.file_name,data)
        from app.services.party_resolution import recheck_tax_evidence
        data=_with_corrections(data,doc.corrections)
        data=recheck_tax_evidence(data,client.trn)
        if not data.get('document_date') and data.get('invoice_date'):
            data={**data,'document_date':data['invoice_date']}
        doc.extracted_data=data; doc.document_type=data.get('document_type')
        kind=source_kind(data)
        if kind in SUPPORTING:
            doc.document_type=kind
            if kind!='supporting_file':
                try: await verify_source_quality(db,doc)
                except HTTPException as exc:
                    return await set_review(db,doc,'needs_attention',[{'code':'source_quality','category':'extraction_evidence','message':str(exc.detail)}])
            return await set_review(db,doc,'supporting_document',[{'code':'supporting_only','category':'supporting_evidence',
                'message':'Retained as supporting evidence. No separate voucher is needed.'}])
        if kind=='bank_statement':
            return await set_review(db,doc,'needs_attention',[{'code':'statement_match','category':'bank_reconciliation','message':data.get('statement_review') or 'Open Bank Reconciliation to review and match this statement.'}])
        if kind == 'journal_voucher' and not data.get('journal_entries'):
            raise HTTPException(422,'Review and create this internal voucher with explicit ledger and debit/credit choices before batch approval')
        side=data.get('verified_declared_side')
        if not side:
            side={'receipt':'our_receipt_voucher','payment_voucher':'our_payment_voucher',
                  'bank_charges_voucher':'bank_charges_voucher','bank_interest_received_voucher':'bank_interest_received_voucher',
                  'journal_voucher':'journal_voucher','contra_voucher':'contra_voucher'}.get(kind)
        if not doc.declared_side and side: doc.declared_side=side
        if not doc.declared_side: raise HTTPException(422,'The document type or company role needs review')
        if not (data.get('document_date') or data.get('invoice_date')):
            raise HTTPException(422,'Review the missing document date before preparing the entry')
        await db.flush()
        try:
            if decision:
                from app.api.v1.documents import prepare_document_voucher
                from app.services.continuous_checks import journal
                if client.period_locked_until:
                    from datetime import date as calendar_date
                    try:
                        day=calendar_date.fromisoformat(str(data["document_date"]))
                    except (TypeError,ValueError) as exc:
                        raise HTTPException(422,"Verify document date before preparation.") from exc
                    if day<=client.period_locked_until:
                        raise HTTPException(422,"The accounting period is locked.")
                result=await prepare_document_voucher(doc.id,db,user,decision=decision)
                draft=await db.get(Voucher,result["voucher_id"])
                if draft.status!="draft" or draft.client_id!=doc.client_id or draft.tenant_id!=doc.tenant_id:
                    raise HTTPException(409,"Draft identity changed.")
                try:
                    journal(draft.ledger_entries)
                except ValueError as exc:
                    raise HTTPException(422,"Check the proposed journal before drafting.") from exc
                await db.commit()
            else:
                await create_voucher_from_document(doc.id,db,user)
        except HTTPException as exc:
            # Preserve the exact normalized source and side that the reviewer will sign.
            if exc.status_code == 422 and str(exc.detail).startswith("The extracted document needs a field review"):
                return await set_review(db, doc, "needs_attention", [{"message": exc.detail}])
            raise
        v=(await db.execute(select(Voucher).where(Voucher.document_id==doc.id,Voucher.tenant_id==doc.tenant_id,
            Voucher.status.notin_(['rejected','cancelled_in_tally'])))).scalar_one()
    await refresh_settlement(db,doc,v,client,user)
    if v.status=='draft' and not v.tally_linked_posting:
        replacement = await _refresh_nonstock_draft(db, doc, v, client, user)
        if replacement:
            return await set_review(db,doc,'ready_for_review',voucher=replacement,client=client)
        # The rebuilt draft still needs its goods notes and stock checks below.
        v = await _refresh_service_income_draft(db, doc, v, client, user) or v
        v = await _refresh_capital_draft(db, doc, v, client, user) or v
        replacement = await _refresh_missing_stock_draft(db, doc, v, client, user)
        if replacement:
            return await _prepare_review(db, doc, replacement, client, user)
        if v.voucher_type in ('Sales','Purchase') and v.invoice_subtype=='item_invoice':
            edited = (await db.execute(select(AuditLog.id).filter_by(tenant_id=client.tenant_id,
                client_id=client.id,entity_type='voucher',entity_id=v.id,action='trading_details_updated')
                .limit(1))).first()
            if edited:
                return await _prepare_review(db,doc,v,client,user)
            from app.services.delivery_allocation import allocate_delivery_notes, requires_linked_notes
            # Draft proposals must be refreshable when supporting notes or
            # company item mappings arrive later. The immutable snapshot check
            # belongs to the approved posting path, not draft preparation.
            linked = v.logistics_mode == 'linked_notes' or await requires_linked_notes(db, doc,
                doc.extracted_data or {}, purchase=v.voucher_type=='Purchase', existing_notes=v.receipt_notes or v.delivery_notes)
            if linked:
                notes,ready,reason=await allocate_delivery_notes(db,doc,doc.extracted_data or {},v.stock_items or [],
                    purchase=v.voucher_type=='Purchase',item_aliases=company_item_aliases(client))
                if not ready: raise HTTPException(422,reason)
                if v.voucher_type=='Purchase':
                    v.receipt_notes=notes; v.delivery_notes=[]
                else:
                    v.delivery_notes=notes; v.receipt_notes=[]
                v.logistics_mode='linked_notes'
        if v.voucher_type in ('Credit Note','Debit Note') and v.invoice_subtype=='item_invoice' and not v.stock_items:
            from app.api.v1.vouchers import restore_return_stock
            await restore_return_stock(v.id,db,user)
    await db.commit()
    # Persist conservative catalog aliases before presenting a proposal. Approval
    # validates these saved values rather than changing what the reviewer saw.
    if v.status=='draft' and not v.tally_linked_posting and v.invoice_subtype=='item_invoice' and v.stock_items:
        if not client.tally_company or not (client.tally_setup or {}).get("company_guid"):
            raise HTTPException(422,"Verify the Tally company setup before checking inventory.")
        from app.api.v1.vouchers import _trading_details
        from app.services.linked_tally import TallyGateway
        details=_trading_details(v)
        gateway=TallyGateway(client,client.tally_company,v.voucher_date,v.voucher_date)
        catalog=await gateway.inventory_masters({s.name for s in details.stock_items})
        details,mappings,learned=_resolve_source_locations(details,catalog,client)
        if v.voucher_type=='Sales' and details.logistics_mode!='linked_notes':
            # Without a delivery note, use the warehouse printed on the invoice itself.
            from app.services.linked_tally import inventory_key
            printed=normalize_logistics_locations(doc.extracted_data or {})
            places=[g for g in catalog['godowns'] if inventory_key(g)==inventory_key(printed.get('godown'))]
            if len(places)==1 and not printed.get('location_review'):
                details.stock_items=[row if row.godown else row.model_copy(update={'godown':places[0]})
                                     for row in details.stock_items]
        payload=details.model_dump(mode='json')
        v.stock_items=payload['stock_items']; v.delivery_notes=payload['delivery_notes']; v.receipt_notes=payload['receipt_notes']
        updated_mappings={**(client.tally_inventory_mappings or {}),catalog['company_guid']:mappings}
        if learned and updated_mappings!=client.tally_inventory_mappings:
            client.tally_inventory_mappings=updated_mappings
            from app.services.accounting_jobs import enqueue_company_preparation
            event='maps:'+hashlib.sha256(json.dumps(updated_mappings,sort_keys=True).encode()).hexdigest()[:32]
            await enqueue_company_preparation(db,client.id,client.tenant_id,user.id,event)
        await db.commit()
    return await _prepare_review(db,doc,v,client,user)
