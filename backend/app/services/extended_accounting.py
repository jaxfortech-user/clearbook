"""Reviewed source-to-AED accounting. No inferred rates or tax eligibility.

The original extraction remains unchanged. Every advanced calculation is bound
to its source revision and verified company identity, then included in approval.
"""
import copy
import hashlib
import json
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from fastapi import HTTPException

CENT=Decimal('.01')
def money(value):
    try:result=Decimal(str(value or 0))
    except (InvalidOperation,ValueError,TypeError) as exc:raise ValueError("A finite accounting amount is required") from exc
    if not result.is_finite(): raise ValueError('A finite accounting amount is required')
    return result
def rounded(value):return money(value).quantize(CENT,rounding=ROUND_HALF_UP)

class BillAllocation(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    reference:str=Field(min_length=1,max_length=255)
    amount:Decimal=Field(gt=0,max_digits=15,decimal_places=2)
    kind:Literal['invoice','advance']='invoice'

class AccountingTerms(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    source_currency:Literal['AED','USD']='AED'
    aed_per_unit:Decimal=Field(default=Decimal(1),gt=0,le=1000000,max_digits=18,decimal_places=8)
    rate_date:date|None=None
    rate_evidence:str|None=Field(default=None,max_length=1000)
    tax_treatment:Literal['standard','zero_rated','exempt','reverse_charge_services','import_goods']='standard'
    tax_basis_evidence:str|None=Field(default=None,max_length=1000)
    recoverable_fraction:Decimal=Field(default=Decimal(1),ge=0,le=1,max_digits=7,decimal_places=6)
    reverse_charge_rate:Decimal|None=Field(default=None,gt=0,le=100,max_digits=6,decimal_places=3)
    input_tax_ledger:str|None=Field(default=None,max_length=255)
    output_tax_ledger:str|None=Field(default=None,max_length=255)
    input_tax_accounts:dict[str,str]=Field(default_factory=dict,max_length=20)
    output_tax_accounts:dict[str,str]=Field(default_factory=dict,max_length=20)
    import_taxable_value:Decimal|None=Field(default=None,gt=0,max_digits=15,decimal_places=2)
    nonrecoverable_tax_ledger:str|None=Field(default=None,max_length=255)
    forex_gain_ledger:str|None=Field(default=None,max_length=255)
    forex_loss_ledger:str|None=Field(default=None,max_length=255)
    allocations:list[BillAllocation]=Field(default_factory=list,max_length=100)
    freight_allocation:Literal['none','value','quantity']='none'
    charge_classifications:list[Literal['freight','insurance','customs_duty']]=Field(default_factory=list,max_length=50)
    invoice_discounts:list[Decimal]=Field(default_factory=list,max_length=10)
    retention_amount:Decimal=Field(default=Decimal(0),ge=0,max_digits=15,decimal_places=2)
    retention_ledger:str|None=Field(default=None,max_length=255)
    retention_due:date|None=None
    retention_evidence:str|None=Field(default=None,max_length=1000)
    transaction_kind:Literal['invoice','advance_receipt','advance_payment','advance_tax_invoice','advance_application','retention_release']='invoice'
    advance_ledger:str|None=Field(default=None,max_length=255)
    advance_reference:str|None=Field(default=None,max_length=255)
    asset_treatment:Literal['capitalize','expense']|None=None
    asset_basis:str|None=Field(default=None,max_length=1000)
    reviewed_expense_ledger:str|None=Field(default=None,max_length=255)
    @model_validator(mode='after')
    def evidence(self):
        if self.asset_treatment and (not self.asset_basis or not self.reviewed_expense_ledger or self.transaction_kind!='invoice'):
            raise ValueError('Record the company policy basis and exact ledger for the asset decision')
        if self.asset_basis and not self.asset_treatment:
            raise ValueError('Select capitalization or expense treatment')
        if self.source_currency!='AED' and not (self.rate_date and self.rate_evidence):
            raise ValueError('Review the dated AED exchange rate and its evidence')
        if self.source_currency=='AED' and self.aed_per_unit!=1:
            raise ValueError('AED sources use an exchange rate of one')
        if self.tax_treatment!='standard' and not self.tax_basis_evidence:
            raise ValueError('Review and document the tax treatment basis')
        if self.tax_treatment in {'reverse_charge_services','import_goods'} and not (self.reverse_charge_rate and self.input_tax_ledger and self.output_tax_ledger):
            raise ValueError('Review both reverse-charge tax accounts and the explicit rate')
        if self.tax_treatment=='import_goods' and self.import_taxable_value is None:
            raise ValueError('Review the customs/import taxable value separately from supplier invoice costs')
        for mapping in (self.input_tax_accounts,self.output_tax_accounts):
            for rate,name in mapping.items():
                if not 0<money(rate)<=100 or not name or len(name)>255:
                    raise ValueError('Each tax account mapping needs a positive rate and ledger name')
        if self.recoverable_fraction<1 and not self.nonrecoverable_tax_ledger:
            raise ValueError('Select the nonrecoverable tax expense account')
        if self.retention_amount and not (self.retention_ledger and self.retention_due and self.retention_evidence):
            raise ValueError('Review the retention ledger, due date and contract evidence')
        if self.transaction_kind!='invoice' and not (self.advance_ledger and self.advance_reference):
            raise ValueError('Review the advance/retention ledger and reference')
        if len({a.reference.casefold() for a in self.allocations})!=len(self.allocations):
            raise ValueError('Combine repeated bill references before review')
        if any(not d.is_finite() or d<=0 for d in self.invoice_discounts):
            raise ValueError('Discount amounts must be positive and finite')
        from app.services.trading_details import require_xml_text
        require_xml_text(v for v in self.model_dump().values() if isinstance(v,str))
        return self

def internal_purchase(data):
    from app.services.line_classification import line_kind
    lines = data.get("line_items")
    return (data.get("document_type") in ("purchase_invoice","supplier_invoice")
            and isinstance(lines,list) and bool(lines)
            and all(isinstance(line,dict) and line_kind(line)=="asset" for line in lines))


def check_asset_approval(doc,client,voucher):
    if (doc.client_id,doc.tenant_id)!=(client.id,client.tenant_id):
        raise HTTPException(409,"Verify the purchase source and company.")
    if internal_purchase(doc.extracted_data or {}):
        terms = reviewed_terms(doc,client)
        if not terms or not terms.asset_treatment or not voucher.accounting_context:
            raise HTTPException(409,"Review capitalization or expense treatment on the source before approval.")


def asset_account(terms, catalog):
    from app.services.linked_tally import inventory_key
    name = terms.reviewed_expense_ledger
    matches = [n for n in catalog.get("ledger_names",[]) if inventory_key(n)==inventory_key(name)]
    groups = {"capitalize":{"Fixed Assets"}, "expense":{"Direct Expenses","Indirect Expenses"}}
    return matches==[name] and catalog.get("ledger_groups",{}).get(inventory_key(name)) in groups.get(terms.asset_treatment,set())


async def verify_asset_account(client, terms):
    if not terms.asset_treatment:
        return
    from app.services.ledger_import import live
    from app.services.master_catalog import attach_chart
    guid = (client.tally_setup or {}).get("company_guid")
    catalog = {}
    if guid:
        attach_chart(catalog, await live(client,guid))
    if not asset_account(terms,catalog):
        raise HTTPException(409,"Check the exact company ledger name and its fixed asset or expense group in Tally.")


def source_hash(doc,version=3):
    data=doc.extracted_data or {}
    keys=('document_type','vendor_name','buyer_name','vendor_trn','buyer_trn','document_number','invoice_number','document_date','invoice_date','currency','total_amount','subtotal',
          'vat_amount','vat_rate','discount_amount','line_items','journal_entries','source_text','additional_charges',
          'tax_treatment','settlement_allocations','extraction_coverage','source_evidence_review')
    if version==1:keys=tuple(k for k in keys if k not in ('document_type','vendor_name','buyer_name','vendor_trn','buyer_trn'))
    if version>=3:keys=(*keys,'manufacturing_inputs','manufacturing_outputs')
    value=dict(content_hash=doc.content_hash,corrections=doc.corrections,source={k:data.get(k) for k in keys})
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()

def reviewed_terms(doc,client):
    review=getattr(doc,'accounting_review',None)
    if not review:return None
    if (review.get('source_hash')!=source_hash(doc,review.get('source_hash_version',1)) or review.get('company_guid')!=(client.tally_setup or {}).get('company_guid')
            or review.get('client_id')!=client.id or review.get('tenant_id')!=client.tenant_id):
        raise HTTPException(409,'Accounting terms no longer match this source or company. Review them again.')
    return AccountingTerms.model_validate(review['terms'])

def same_terms(stored,terms):
    return AccountingTerms.model_validate(stored).model_dump(mode='json')==terms.model_dump(mode='json')

def validate_context(doc,client,voucher):
    context=getattr(voucher,'accounting_context',None)
    if not context:return
    terms=reviewed_terms(doc,client)
    if not terms or not same_terms(context.get('terms'),terms):
        raise HTTPException(409,'Extended accounting terms changed; review the current source again')
    entries=voucher.approved_entries or voucher.ledger_entries
    if entries!=context.get('expected_entries'):
        raise HTTPException(409,'Extended accounting entries changed; prepare a fresh reviewed proposal')
    data,_=prepare_source(doc.extracted_data,terms)
    if rounded(voucher.amount)!=rounded(data['total_amount']) or str(voucher.currency).upper()!='AED':
        raise HTTPException(409,'Extended accounting no longer matches the reviewed AED source total')
    if rounded(voucher.tax_amount)!=rounded(data.get('vat_amount')):
        raise HTTPException(409,'Extended accounting tax differs from the reviewed source')

async def validate_available_application(db,doc,client,voucher):
    context=getattr(voucher,'accounting_context',None)
    if not context:return
    terms=reviewed_terms(doc,client)
    await verify_asset_account(client,terms)
    if terms.transaction_kind not in {'advance_application','retention_release'}:return
    data,_=prepare_source(doc.extracted_data,terms)
    try:
        result,_=await apply_advance(db,client,doc,terms,data)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    if result['entries']!=context.get('expected_entries'):
        raise HTTPException(409,'The available advance/retention or final invoice changed. Review the allocation again.')

def allocate(total,weights):
    total=rounded(total);weights=[money(w) for w in weights]
    if not weights or any(w<=0 for w in weights):raise ValueError('Allocation needs positive complete line weights')
    base=sum(weights);remaining=total;out=[]
    for i,w in enumerate(weights):
        share=remaining if i==len(weights)-1 else rounded(total*w/base)
        out.append(share);remaining-=share
    return out

def prepare_source(data,terms):
    """Validate source totals, allocate printed costs, and translate to AED."""
    result=copy.deepcopy(data)
    if str(data.get('currency') or '').upper()!=terms.source_currency:raise ValueError('Review the source currency against the document')
    if terms.source_currency!='AED' and str(terms.rate_date)!=str(data.get('tax_point_date') or data.get('document_date')):
        raise ValueError('The reviewed exchange-rate date must match the source tax point or transaction date')
    kind=data.get('document_type')
    invoice=kind in {'sales_invoice','purchase_invoice','credit_note'}
    lines=result.get('line_items') or []
    if terms.asset_treatment:
        if kind!='purchase_invoice' or not internal_purchase(data):
            raise ValueError('Use this decision only for an internal-use purchase with one common treatment. Review mixed lines separately.')
        result['invoice_subtype']='accounting_invoice'
        for line in lines:
            line['ledger_name']=terms.reviewed_expense_ledger
    if terms.reviewed_expense_ledger:result['default_expense_ledger']=terms.reviewed_expense_ledger
    if terms.allocations:
        source=str(data.get('source_text') or '').casefold()
        if not source or any(a.reference.casefold() not in source for a in terms.allocations):
            raise ValueError('Review each allocated invoice reference against the retained settlement source')
        result.pop('settlement_reference_review',None)
        result['_reviewed_allocations']=True
    net=money(data.get('subtotal'));tax=money(data.get('vat_amount'));total=money(data.get('total_amount'))
    discount=sum(terms.invoice_discounts) if terms.invoice_discounts else money(data.get('discount_amount'))
    if terms.invoice_discounts and discount!=money(data.get('discount_amount')):
        raise ValueError('Reviewed discounts must equal the printed total discount')
    charges=data.get('additional_charges') or []
    if terms.charge_classifications:
        if len(terms.charge_classifications)!=len(charges):raise ValueError('Review a classification for each printed additional charge')
        charges=[{**c,'kind':kind} for c,kind in zip(charges,terms.charge_classifications)]
    charge_total=sum(money(c.get('amount')) for c in charges)
    if invoice and abs(net-discount+charge_total+tax-total)>CENT:
        raise ValueError('Printed subtotal, discounts, charges and tax must reconcile to the source total')
    if charge_total:
        if kind!='purchase_invoice' or terms.freight_allocation=='none' or not lines:
            raise ValueError('Review the purchase cost allocation for the printed additional charges')
        from app.services.line_classification import line_kind
        if any(line_kind(line)!='stock' for line in lines):raise ValueError('Landed-cost allocation requires stock-only source lines')
        if any(c.get('kind') not in {'freight','insurance','customs_duty'} or money(c.get('amount'))<0 for c in charges):
            raise ValueError('Review additional charge classifications and amounts')
        shares=allocate(charge_total,[line.get('amount') if terms.freight_allocation=='value' else line.get('quantity') for line in lines])
        for line,share in zip(lines,shares):
            line['allocated_landed_cost']=str(share);line['amount']=float(money(line['amount'])+share)
            line['unit_price']=float((money(line['amount'])+money(line.get('discount_amount')))/money(line['quantity']))
        result['subtotal']=float(net+charge_total)
        result.pop('additional_charges',None)
    if terms.tax_treatment in {'zero_rated','exempt'} and tax:
        raise ValueError('Zero-rated/exempt source cannot have charged VAT')
    if terms.tax_treatment in {'reverse_charge_services','import_goods'}:
        if kind!='purchase_invoice' or tax:raise ValueError('Self-accounted import tax requires a supplier purchase without charged UAE VAT')
        result['tax_treatment']='reviewed_self_accounted'
        result['_reviewed_tax']=True
    factor=terms.aed_per_unit
    for k in ('subtotal','vat_amount','total_amount','discount_amount'):
        if result.get(k) is not None:result[k]=float(rounded(money(result[k])*factor))
    for line in lines:
        for k in ('amount','discount_amount'):
            if line.get(k) is not None:line[k]=float(rounded(money(line[k])*factor))
        if line.get('unit_price') is not None:line['unit_price']=float((money(line['unit_price'])*factor).quantize(Decimal('.000001'),rounding=ROUND_HALF_UP))
    result['currency']='AED'
    context=dict(version=1,source_currency=terms.source_currency,source_total=str(total),aed_per_unit=str(factor),
        source_tax=str(tax),rate_date=str(terms.rate_date) if terms.rate_date else None,
        rate_evidence=terms.rate_evidence,tax_treatment=terms.tax_treatment,terms=terms.model_dump(mode='json'))
    return result,context

def finish_suggestion(result,data,terms,context):
    result=copy.deepcopy(result)
    if result.get('needs_review'):return result
    entries=result['entries'];kind=result['voucher_type'];purchase=kind in {'Purchase','Debit Note'}
    if terms.transaction_kind in {'advance_receipt','advance_payment'}:
        expected_kind='Receipt' if terms.transaction_kind=='advance_receipt' else 'Payment'
        if kind!=expected_kind or money(data.get('vat_amount')):
            raise ValueError('Pure advances require a receipt/payment source without charged VAT; tax advances require an advance tax invoice')
        bank=next((e for e in entries if e['is_debit']==(kind=='Receipt')),None)
        if bank is None:raise ValueError('Confirm the advance bank/cash entry')
        entries=[bank,dict(ledger_name=terms.advance_ledger,is_debit=kind=='Payment',amount=float(result['total_amount']))]
        context['advance_reference']=terms.advance_reference
    import re
    context['tax_accounts']=[]
    for entry in entries:
        match=re.fullmatch(r'(Input|Output) VAT (\d+(?:\.\d+)?)%',entry['ledger_name'])
        if match:
            rate=money(match[2]);mapping=terms.input_tax_accounts if match[1]=='Input' else terms.output_tax_accounts
            alias=next((name for k,name in mapping.items() if money(k)==rate),None)
            entry['ledger_name']=alias or (terms.input_tax_ledger if match[1]=='Input' else terms.output_tax_ledger) or entry['ledger_name']
            context['tax_accounts'].append(dict(name=entry['ledger_name'],rate=str(rate)))
    if terms.tax_treatment in {'reverse_charge_services','import_goods'}:
        base=rounded(terms.import_taxable_value*terms.aed_per_unit) if terms.tax_treatment=='import_goods' else money(data.get('subtotal'))-money(data.get('discount_amount'))
        output=rounded(base*terms.reverse_charge_rate/100);recover=rounded(output*terms.recoverable_fraction)
        entries.append(dict(ledger_name=terms.output_tax_ledger,is_debit=False,amount=float(output)))
        context['tax_accounts'].append(dict(name=terms.output_tax_ledger,rate=str(terms.reverse_charge_rate)))
        if recover:entries.append(dict(ledger_name=terms.input_tax_ledger,is_debit=True,amount=float(recover)))
        if recover:context['tax_accounts'].append(dict(name=terms.input_tax_ledger,rate=str(terms.reverse_charge_rate)))
        if output-recover:entries.append(dict(ledger_name=terms.nonrecoverable_tax_ledger,is_debit=True,amount=float(output-recover)))
    if terms.transaction_kind=='advance_tax_invoice':
        if kind not in {'Sales','Purchase'} or result.get('stock_items'):
            raise ValueError('A tax advance is an accounting invoice, not a stock delivery')
        operating=next((e for e in entries if e['ledger_name'] in ('Sales Account','Purchase Account',data.get('service_income_ledger')) or
            e['ledger_name']==data.get('default_expense_ledger')),None)
        if not operating:raise ValueError('Review the tax advance net accounting ledger')
        operating['ledger_name']=terms.advance_ledger
        context['advance_reference']=terms.advance_reference
    if terms.allocations and terms.transaction_kind=='invoice':
        if kind not in {'Receipt','Payment'}:raise ValueError('Bill allocations belong to a receipt or payment')
        if any(a.kind!='invoice' for a in terms.allocations):raise ValueError('Use the advance workflow for advance allocations')
        if abs(sum(a.amount for a in terms.allocations)-money(context['source_total']))>CENT:
            raise ValueError('Allocation amounts must equal the source settlement total')
        party=next((e for e in entries if e.get('bill_ref')),None)
        if party is None:party=entries[-1] if kind=='Receipt' else entries[0]
        entries.remove(party)
        shares=allocate(money(result['total_amount']),[a.amount for a in terms.allocations])
        for a,share in zip(terms.allocations,shares):entries.append({**party,'bill_ref':a.reference,'amount':float(share)})
    if terms.retention_amount:
        if kind not in {'Sales','Purchase'}:raise ValueError('Retention applies to a sales/purchase invoice')
        value=rounded(terms.retention_amount*terms.aed_per_unit)
        party=next((e for e in entries if e['is_debit']!=(kind=='Purchase')),None)
        if not party or value>=money(party['amount']):raise ValueError('Retention must be less than the invoice total')
        party['amount']=float(money(party['amount'])-value)
        entries.append(dict(ledger_name=terms.retention_ledger,is_debit=kind=='Sales',amount=float(value)))
    if terms.asset_treatment and (result.get('stock_items') or not any(
            e.get('is_debit') is True and e.get('ledger_name')==terms.reviewed_expense_ledger for e in entries)):
        raise ValueError('Check the asset debit and remove any inventory allocation before proceeding.')
    result['entries']=entries
    context['expected_entries']=copy.deepcopy(entries)
    context['base_total']=str(result['total_amount']);context['base_tax']=str(data.get('vat_amount') or 0)
    context['debit_total']=str(sum(money(e['amount']) for e in entries if e['is_debit']))
    context['credit_total']=str(sum(money(e['amount']) for e in entries if not e['is_debit']))
    if abs(money(context['debit_total'])-money(context['credit_total']))>CENT:raise ValueError('Extended accounting entries do not balance')
    return result

async def apply_advance(db,client,doc,terms,data):
    """Apply a verified advance once; preserve its original tax/currency basis."""
    if terms.transaction_kind not in {'advance_application','retention_release'}:return None
    from sqlalchemy import select
    from app.models.voucher import Voucher
    from app.services.accounting import verified_posting_filters
    candidates=(await db.execute(select(Voucher).where(Voucher.client_id==client.id,
        Voucher.tenant_id==client.tenant_id,Voucher.voucher_date<=date.fromisoformat(data['document_date']),
        *verified_posting_filters()))).scalars().all()
    retention=terms.transaction_kind=='retention_release'
    if retention:
        original=[v for v in candidates if v.bill_ref==terms.advance_reference and
            money(((v.accounting_context or {}).get('terms') or {}).get('retention_amount'))>0]
    else:
        original=[v for v in candidates if (v.accounting_context or {}).get('advance_reference')==terms.advance_reference]
    if len(original)!=1:raise ValueError('Select one verified original advance from this company')
    prior=original[0];context=prior.accounting_context;prior_terms=context['terms']
    account=prior_terms['retention_ledger'] if retention else prior_terms['advance_ledger']
    if account!=terms.advance_ledger or prior.currency!='AED' or terms.source_currency!='AED':
        raise ValueError('Advance application must use its verified AED ledger and currency')
    if prior.voucher_type not in {'Receipt','Payment','Sales','Purchase'}:raise ValueError('The original is not a supported advance')
    customer=prior.voucher_type in {'Receipt','Sales'}
    total=money(data['total_amount'])
    from app.services.bill_ledger import bill_rows
    bills={(r['party'].casefold(),r['reference'].upper()):r for r in await bill_rows(db,client,date.fromisoformat(data['document_date']))}
    if not retention and (not terms.allocations or abs(sum(a.amount for a in terms.allocations)-total)>CENT):
        raise ValueError('Review the final-invoice allocation for the advance application')
    for a in [] if retention else terms.allocations:
        b=bills.get(((prior.party_name or '').casefold(),a.reference.upper()))
        if not b or b['side']!=('ar' if customer else 'ap') or a.amount>money(b['outstanding'])+CENT:
            raise ValueError('Advance application exceeds a verified final invoice for the original party')
    original_key='retention_original_id' if retention else 'advance_original_id'
    value_key='retention_applied' if retention else 'advance_applied'
    used=sum(money((v.accounting_context or {}).get(value_key)) for v in candidates
        if (v.accounting_context or {}).get(original_key)==prior.id)
    # Include pending approved applications so concurrent approvals cannot spend
    # the same advance twice. The posting path repeats this under its lock.
    pending=(await db.execute(select(Voucher).where(Voucher.client_id==client.id,Voucher.tenant_id==client.tenant_id,
        Voucher.document_id!=doc.id,Voucher.tally_verified_at.is_(None),
        Voucher.status.in_(['approved','queued_for_tally','posting_to_tally','verification_failed'])))).scalars().all()
    used+=sum(money((v.accounting_context or {}).get(value_key)) for v in pending
        if (v.accounting_context or {}).get(original_key)==prior.id)
    available=(rounded(money(prior_terms['retention_amount'])*money(context['aed_per_unit'])) if retention else money(prior.amount))-used
    if total<=0 or total>available+CENT:raise ValueError('The advance is already allocated or has insufficient remaining value')
    if retention:
        if not prior_terms.get('retention_due') or data['document_date']<prior_terms['retention_due']:
            raise ValueError('Review the retention release date against the agreed due date')
        entries=[dict(ledger_name=prior.party_name,is_debit=customer,amount=float(total),bill_ref=data['document_number'],bill_type='New Ref'),
            dict(ledger_name=account,is_debit=not customer,amount=float(total))]
        return dict(voucher_type='Journal',invoice_subtype='accounting_invoice',currency='AED',total_amount=float(total),
            entries=entries,stock_items=[],narration=f"{data['document_number']} Retention released from {terms.advance_reference}"),dict(
            retention_original_id=prior.id,retention_applied=str(total),retention_side='ar' if customer else 'ap',counterparty=prior.party_name)
    tax=money(context.get('base_tax'))
    reverse_tax=rounded(tax*total/money(prior.amount)) if prior_terms['transaction_kind']=='advance_tax_invoice' else Decimal(0)
    net=total-reverse_tax
    entries=[dict(ledger_name=terms.advance_ledger,is_debit=customer,amount=float(net))]
    if reverse_tax:
        ledger=prior_terms.get('output_tax_ledger') if customer else prior_terms.get('input_tax_ledger')
        if not ledger:raise ValueError('The advance tax account must be explicitly mapped before application')
        entries.append(dict(ledger_name=ledger,is_debit=customer,amount=float(reverse_tax)))
    entries += [dict(ledger_name=prior.party_name,is_debit=not customer,amount=float(a.amount),bill_ref=a.reference,bill_type='Agst Ref') for a in terms.allocations]
    return dict(voucher_type='Journal',invoice_subtype='accounting_invoice',currency='AED',total_amount=float(total),
        entries=entries,stock_items=[],narration=f"{data['document_number']} Advance {terms.advance_reference} applied to verified final invoice"),dict(
        advance_original_id=prior.id,advance_applied=str(total),counterparty=prior.party_name)

async def settlement_fx(db,client,result,terms,context):
    if result.get('needs_review') or result.get('voucher_type') not in {'Receipt','Payment'} or terms.transaction_kind!='invoice':
        return result
    if terms.source_currency=='AED':return result
    from app.services.bill_ledger import bill_rows
    data=context['calculation_source']
    bills={(b['party'].casefold(),b['reference'].upper()):b for b in await bill_rows(db,client,date.fromisoformat(data['document_date']))}
    entries=result['entries'];party_rows=[e for e in entries if e.get('bill_ref')]
    if not party_rows:raise ValueError('A foreign-currency settlement needs explicit original invoice allocations')
    source_allocations={a.reference.upper():a.amount for a in terms.allocations}
    if not source_allocations and len(party_rows)==1:source_allocations[party_rows[0]['bill_ref'].upper()]=money(context['source_total'])
    context['foreign_allocations']=[];carrying=Decimal(0)
    for e in party_rows:
        key=(e['ledger_name'].casefold(),e['bill_ref'].upper());bill=bills.get(key)
        foreign=source_allocations.get(key[1])
        if not bill or foreign is None or bill.get('source_currency')!=terms.source_currency:
            raise ValueError('Foreign settlement must match a verified bill in the same source currency')
        if foreign>money(bill['foreign_outstanding'])+CENT:raise ValueError('Foreign allocation exceeds the remaining source-currency bill')
        value=rounded(foreign*money(bill['aed_per_unit']))
        if abs(foreign-money(bill['foreign_outstanding']))<=CENT:value=money(bill['outstanding'])
        e['amount']=float(value);carrying+=value
        context['foreign_allocations'].append(dict(party=e['ledger_name'],reference=e['bill_ref'],amount=str(foreign),base_amount=str(value)))
    cash=money(result['total_amount']);delta=cash-carrying;receipt=result['voucher_type']=='Receipt'
    if delta:
        gain=(delta>0)==receipt
        ledger=terms.forex_gain_ledger if gain else terms.forex_loss_ledger
        if not ledger:raise ValueError('Select the realised exchange gain/loss account before settling this bill')
        entries.append(dict(ledger_name=ledger,is_debit=not gain,amount=float(abs(delta))))
    context['expected_entries']=copy.deepcopy(entries)
    context['debit_total']=str(sum(money(e['amount']) for e in entries if e['is_debit']))
    context['credit_total']=str(sum(money(e['amount']) for e in entries if not e['is_debit']))
    return result
