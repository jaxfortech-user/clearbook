"""Prepare single-date physical returns from the original invoice and source note."""
import re
from decimal import Decimal
from sqlalchemy import select,func
from fastapi import HTTPException
from app.models.client import Client
from app.models.document import Document
from app.models.voucher import Voucher
from app.services.credit_note_reference import normalize_credit_reference
from app.services.trading_details import normalize_stock_items, StockLine


def item_key(value):
    text = re.sub(r'^\s*[A-Z0-9_-]+\s+/\s+', '', str(value or ''), flags=re.I)
    return re.sub(r'[^a-z0-9]', '', text.casefold())


def unit_key(value):
    value = str(value or '').strip().casefold()
    return {'pieces':'pcs','piece':'pcs','nos':'pcs','metres':'metre','meter':'metre'}.get(value,value)


def compact_return(credit, note, ref, number, supplier, stock):
    """A single printed return row can borrow the unit only from matching credit and invoice lines."""
    from app.services.resolution import printed_pair
    from app.services.source_decisions import usable
    if not all(usable(d) and not d.get("trn_review") for d in (credit,note)):
        return None
    left,right=printed_pair(credit["source_text"]),printed_pair(note["source_text"])
    if not left or left!=right or len(stock)!=1:
        return None
    rows=note.get("line_items") or []
    if len(rows)!=1 or len(credit.get("line_items") or [])!=1:
        return None
    text=note["source_text"]
    tables=re.findall(r"(?im)^Item[ \t]*\r?\nReturned[ \t]*\r?\nBatch[ \t]*\r?\n"
                      r"([^\r\n]+)\r?\n(\d+(?:\.\d+)?)\r?\n([\w/-]+)[ \t]*\r?$",text)
    if len(tables)!=1 or len(re.findall(r"(?im)^Batch\b",text))!=1:
        return None
    name,qty,batch=tables[0]
    line=rows[0]
    per=stock[0].get("per") or stock[0].get("unit")
    if (not per or item_key(name)!=item_key(line.get("description") or line.get("name"))
            or Decimal(qty)<=0 or Decimal(qty)!=Decimal(str(line.get("quantity") or 0))
            or any(x.get("batch") and x["batch"]!=batch for x in (line,stock[0],credit["line_items"][0]))
            or not re.search(r"(?i)\b"+re.escape(per)+r"\s*/\s*batch\s+"+re.escape(batch)+r"(?=\s|$)",credit["source_text"])
            or len(re.findall(r"(?im)^Reference\s*:\s*"+re.escape(number)+r"(?=\s|$)",text))!=1):
        return None
    patterns=(r"Return from ([^.;\r\n]+) against "+re.escape(ref) if supplier else
              r"Original "+re.escape(ref)+r"\.[^.;\r\n]*?received into ([^.;\r\n]+)")
    locations=re.findall(r"(?im)^"+patterns+r"\.?[ \t]*\r?$",text)
    if (len(locations)!=1 or len(re.findall(r"(?i)\b(?:original|against)\s+",text))!=1
            or re.search(r"(?i)\b(?:out of|transferred to|delivered to)\b",text)):
        return None
    place=locations[0].strip()
    if not place or any(x.get("godown") and x["godown"]!=place for x in (stock[0],line)):
        return None
    return place,batch,[{**line,"unit":line.get("unit") or line.get("per") or per}]


async def prepare_return_stock(db, doc, stock, voucher_type, *, decision=None):
    if not stock or voucher_type not in ('Debit Note','Credit Note'):
        return stock
    data = doc.extracted_data or {}
    ref = data.get('reference_invoice_number')
    kind = 'Purchase' if voucher_type == 'Debit Note' else 'Sales'
    party = data.get('vendor_name' if voucher_type == 'Debit Note' else 'buyer_name')
    originals = (await db.execute(select(Voucher).where(
        Voucher.tenant_id == doc.tenant_id, Voucher.client_id == doc.client_id,
        func.lower(Voucher.bill_ref) == str(ref or '').casefold(), Voucher.voucher_type == kind,
        func.lower(Voucher.party_name)==str(party or '').strip().casefold(),
        Voucher.status.in_(['synced_to_tally','posted_to_tally']),
        Voucher.tally_verified_at.is_not(None),
    ))).scalars().all()
    if not originals and decision:
        from app.services.decision_engine import return_candidate
        drafts=(await db.scalars(select(Voucher).where(
            Voucher.tenant_id==doc.tenant_id,Voucher.client_id==doc.client_id,
            func.lower(Voucher.bill_ref)==str(ref or '').casefold(),Voucher.voucher_type==kind,
            func.lower(Voucher.party_name)==str(party or '').strip().casefold(),
            Voucher.status=='draft').with_for_update())).all()
        if len(drafts)==1 and return_candidate(doc,drafts[0],decision):
            originals=drafts
    if len(originals) != 1:
        raise HTTPException(422,'A physical return needs one verified original invoice for this company')
    original = originals[0]
    prior_returns=(await db.execute(select(Voucher).where(Voucher.tenant_id==doc.tenant_id,
        Voucher.client_id==doc.client_id,Voucher.document_id!=doc.id,Voucher.voucher_type==voucher_type,
        func.lower(Voucher.reference_invoice)==str(ref or '').casefold(),
        func.lower(Voucher.party_name)==str(party or '').strip().casefold(),
        Voucher.status.in_(['approved','queued_for_tally','posting_to_tally','verification_failed','synced_to_tally','posted_to_tally'])
    ))).scalars().all()
    already={}
    for returned in prior_returns:
        for line in normalize_stock_items(returned.stock_items,voucher_type):
            k=item_key(line['name']);already[k]=already.get(k,Decimal(0))+Decimal(str(line['quantity']))
    if item_key(original.party_name) != item_key(party):
        raise HTTPException(422,'The original invoice belongs to a different return party')
    references = set(re.findall(r'\bPhysical\s+return\s+reference\s*[:#]?\s*([A-Z0-9][A-Z0-9/_-]*\d[A-Z0-9/_-]*)',
                                data.get('source_text') or '', re.I))
    compact=re.findall(r"(?im)^Original(?: invoice)?\s+([\w/-]+)\s*\|\s*(Return note|Dispatch)\s+([\w/-]+)\.?[ \t]*\r?$",
                       data.get("source_text") or "")
    if compact:
        if (len(compact)!=1 or references or not ref or compact[0][0].casefold()!=str(ref).casefold()
                or (compact[0][1].casefold()=="dispatch")!=(voucher_type=="Debit Note")):
            raise HTTPException(422,"Review conflicting return references.")
        references.add(compact[0][2])
    from app.services.return_review import confirmed, confirmed_stock
    if not references and confirmed(doc):
        client = await db.get(Client, doc.client_id)
        return confirmed_stock(doc, client, original, stock, already)
    if not references:
        from app.services.document_links import proven_return
        client = await db.get(Client, doc.client_id)
        proof = await proven_return(db, doc, client, original, stock)
        if proof:
            return confirmed_stock(doc, client, original, stock, already, proof)
    if len(references) != 1:
        raise HTTPException(422,'A physical return needs one explicit supporting return note reference')
    number = next(iter(references))
    docs = (await db.execute(select(Document).where(
        Document.tenant_id == doc.tenant_id, Document.client_id == doc.client_id,
        Document.status.notin_(['uploaded','processing','failed','archived']),
    ))).scalars().all()
    matches = [row for row in docs if str((row.extracted_data or {}).get('document_number') or
               (row.extracted_data or {}).get('invoice_number') or '').casefold() == number.casefold()]
    if len(matches) != 1:
        raise HTTPException(422,f'Upload one supporting return note {number} before preparing the physical return')
    from app.services.accounting_pipeline import verify_source_quality
    if (matches[0].extracted_data or {}).get('intelligence'):
        await verify_source_quality(db,matches[0])
    note = matches[0].extracted_data or {}
    source = note.get('source_text') or ''
    heading = (r'Supplier(?: goods)? return(?: dispatch)? note' if voucher_type == 'Debit Note'
               else r'Customer(?: goods)? return note')
    if not re.search(r'^\s*'+heading+r'\s*$',source,re.I|re.M):
        raise HTTPException(422,'The supporting return note has a different movement direction')
    # A return note also names its related credit note. The extractor can put
    # that number in reference_invoice_number; for this cross-check, trust only
    # the source's explicitly labelled original-invoice reference.
    corrected_fields=[field for field in (note.get('corrected_fields') or [])
                      if field!='reference_invoice_number']
    note_ref = normalize_credit_reference({**note,'document_type':'credit_note',
        'reference_invoice_number':None,'corrected_fields':corrected_fields})
    recovered=compact_return(data,note,ref,number,voucher_type=="Debit Note",stock) if compact else None
    if compact and not recovered:
        raise HTTPException(422,"Verify the printed return parties, invoice, item, unit, quantity, warehouse and batch.")
    if not recovered and (note_ref.get('credit_reference_review') or str(note_ref.get('reference_invoice_number') or '').casefold() != str(ref or '').casefold()):
        raise HTTPException(422,'The return note does not reference the same original invoice')
    day = data.get('document_date') or data.get('invoice_date')
    if (note.get('document_date') or note.get('invoice_date')) != day:
        raise HTTPException(422,'Different return and credit dates need separate reviewed stock movements')
    movement = r'Out\s+of' if voucher_type == 'Debit Note' else r'Into'
    godowns = set(re.findall(r'\b'+movement+r'\s+([^;\r\n]+)',source,re.I))
    batches = set(re.findall(r'\bBatch\s*:\s*([^.;\r\n]+)',source,re.I))
    if not recovered and (len(godowns) != 1 or len(batches) != 1):
        raise HTTPException(422,'The supporting return note needs an unambiguous warehouse and batch')
    godown,batch,note_lines = recovered or (next(iter(godowns)).strip(),next(iter(batches)).strip(),note.get('line_items') or [])
    original_stock = normalize_stock_items(original.stock_items,original.voucher_type)
    result,used = [],set()
    for row in stock:
        key = item_key(row.get('name'))
        prior = [item for item in original_stock if item_key(item.get('name')) == key]
        lines = [item for item in note_lines if item_key(item.get('description') or item.get('name')) == key]
        if key in used or len(prior) != 1 or len(lines) != 1:
            raise HTTPException(422,'Return items must uniquely match the original invoice and supporting return note')
        used.add(key)
        line,old = lines[0],prior[0]
        if (Decimal(str(line.get('quantity') or 0)) != Decimal(str(row['quantity'])) or
            Decimal(str(row['quantity']))+already.get(key,Decimal(0)) > Decimal(str(old['quantity'])) or
            unit_key(line.get('unit') or line.get('per')) != unit_key(row.get('per') or row.get('unit')) or
            unit_key(old.get('per')) != unit_key(row.get('per') or row.get('unit'))):
            raise HTTPException(422,'Return quantity or unit differs from the supporting note or original invoice')
        try:
            result.append(StockLine.model_validate({**row,'name':old['name'],'per':old['per'],
                'godown':godown,'batch':batch}).model_dump(mode='json'))
        except ValueError as exc:
            raise HTTPException(422,"Verify the printed return quantity, rate, amount, warehouse and batch.") from exc
    if len(used) != len(note_lines):
        raise HTTPException(422,'The supporting return note contains unmatched stock lines')
    return result
