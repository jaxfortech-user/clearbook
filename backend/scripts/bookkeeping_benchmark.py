"""Synthetic, source-backed UAE bookkeeping extraction benchmark.

Generation is free and offline. --live uses the application's configured AI
provider on synthetic PDFs only. It never connects to a database or Tally.
Raw responses are cached so accounting fixes can be replayed without AI calls.
"""
import argparse
import copy
import hashlib
import json
import time
from pathlib import Path


def generate(case, path, index=0):
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape
    d = case['data']
    styles = getSampleStyleSheet()
    styles['Normal'].fontSize = 9
    title = d.get('source_title') or {
        'sales_invoice': 'TAX INVOICE', 'purchase_invoice': 'TAX INVOICE',
        'credit_note': 'CREDIT NOTE', 'journal_voucher': 'JOURNAL VOUCHER',
        'receipt': 'RECEIPT VOUCHER', 'payment_voucher': 'PAYMENT VOUCHER',
        'contra_voucher': 'CONTRA VOUCHER', 'petty_cash': 'PETTY CASH VOUCHER',
        'bank_charges_voucher': 'BANK CHARGES ADVICE', 'bank_interest_received_voucher': 'BANK INTEREST ADVICE',
    }.get(d['document_type'], d['document_type'].replace('_', ' ').upper())
    story = [Paragraph('SYNTHETIC TEST DOCUMENT - NOT FOR POSTING TO CUSTOMER BOOKS', styles['Normal']),
             Spacer(1, 10), Paragraph(title, styles['Title']), Spacer(1, 10)]
    def para(text): story.append(Paragraph(escape(str(text)), styles['Normal']))
    para('Supplier / issuer')
    para(d['vendor_name']); para('TRN: ' + str(d.get('vendor_trn') or 'Not stated'))
    para(d.get('vendor_address', '')); para('Dubai, United Arab Emirates')
    story.append(Spacer(1, 8))
    para('Buyer / bill to')
    para(d['buyer_name']); para('TRN: ' + str(d.get('buyer_trn') or 'Not stated'))
    para(d.get('buyer_address', '')); para('Dubai, United Arab Emirates')
    story.append(Spacer(1, 10))
    para('Document number: ' + d['document_number']); para('Document date: ' + d['document_date'])
    para('Currency: ' + d['currency'])
    if d.get('reference_invoice_number'): para('Original invoice: ' + d['reference_invoice_number'])
    if d.get('settles_invoice_number'): para('Against invoice: ' + d['settles_invoice_number'])
    if d.get('payment_method'): para('Payment method: ' + d['payment_method'])
    if d.get('bank_account'): para('Bank ledger: ' + d['bank_account'])
    if d.get('exchange_rate'):para('Exchange rate: AED '+str(d['exchange_rate'])+' per '+str(d['currency'])+'; rate date '+d['document_date'])
    for allocation in d.get('settlement_allocations') or []:
        para('Against invoice: '+allocation['reference']+'; allocated amount: '+str(allocation['amount']))
    for charge in d.get('additional_charges') or []:
        para('Additional '+charge['kind']+' charge excluding VAT: '+str(charge['amount']))
    if d.get('retention_amount'):para('Contract retention withheld: '+str(d['retention_amount'])+'; due '+str(d.get('retention_due_date') or ''))
    if d.get('advance_reference'):para('Advance reference: '+d['advance_reference'])
    if d.get('tax_treatment'): para('Tax treatment: ' + d['tax_treatment'])
    if d.get('price_includes_vat'): para('Printed unit prices and line amounts include VAT at 5%.')
    if d.get('vendor_gstin'): para('Supplier GSTIN: ' + d['vendor_gstin'])
    if d.get('buyer_gstin'): para('Buyer GSTIN: ' + d['buyer_gstin'])
    story.append(Spacer(1, 12))
    rows = [['Description', 'Qty', 'Unit', 'Rate', 'Discount', 'Line amount', 'VAT %']]
    if d.get('journal_entries'):
        rows = [['Ledger name', 'Debit AED', 'Credit AED']]
        rows += [[x['ledger_name'], str(x.get('debit') or 0), str(x.get('credit') or 0)] for x in d['journal_entries']]
        widths = [330, 85, 85]
    else:
        rows += [[x['description'], str(x.get('quantity', '')), x.get('unit', ''), str(x.get('unit_price', '')),
                  str(x.get('discount_amount') or 0), str(x.get('amount', '')), str(x.get('vat_rate', d.get('vat_rate')) or 0)] for x in d.get('line_items') or []]
        widths = [188, 32, 46, 53, 51, 80, 50]
    if len(rows) > 1:
        rows = [[Paragraph(escape(str(cell)), styles['Normal']) for cell in row] for row in rows]
        table = Table(rows, colWidths=widths, repeatRows=1)
        table.setStyle(TableStyle([('BACKGROUND', (0,0), (-1,0), [colors.HexColor('#dce8f3'), colors.HexColor('#e6eddc'), colors.HexColor('#eee3ed')][index % 3]),
            ('VALIGN', (0,0), (-1,-1), 'TOP'), ('GRID', (0,0), (-1,-1), .4, colors.lightgrey),
            ('TOPPADDING',(0,0),(-1,-1),7), ('BOTTOMPADDING',(0,0),(-1,-1),7)]))
        story += [table, Spacer(1,12)]
    para('Subtotal before document discount: ' + str(d.get('subtotal', '')))
    if d.get('discount_amount'): para('Document discount: ' + str(d['discount_amount']))
    para('VAT amount: ' + str(d.get('vat_amount', 0)))
    if d.get('gst_amount'):
        para('GST: ' + str(d['gst_amount'])); para('CGST: ' + str(d.get('cgst_amount'))); para('SGST: ' + str(d.get('sgst_amount')))
    para('Total amount: ' + str(d['total_amount']))
    if d.get('notes'): para('Notes: ' + d['notes'])
    if d.get('multiple_invoices'): para('Invoice number: OTHER-999. This bundle contains another separate invoice.')
    SimpleDocTemplate(str(path), pagesize=(595,842), leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28).build(story)


def field_checks(expected, actual):
    from decimal import Decimal, InvalidOperation
    results = []
    def check(field, value, found):
        if isinstance(value, (int, float)):
            try: matched = abs(Decimal(str(value)) - Decimal(str(found))) <= Decimal('.01')
            except (InvalidOperation, TypeError): matched = False
        else:
            matched = ' '.join(str(value).casefold().split()) == ' '.join(str(found).casefold().split())
            if field in ('vendor_address','buyer_address') and not matched:
                # These synthetic sources print the locality on the following
                # line. Either street-only or the exact full printed address is
                # acceptable; extra or changed address content still fails.
                import re
                norm=lambda s:re.findall(r'\w+',str(s).casefold())
                full=str(value)+', Dubai, United Arab Emirates'
                matched=norm(found) in (norm(value),norm(full))
        results.append(dict(field=field, expected=value, actual=found, matched=matched))
    for key in ('document_number', 'document_date', 'currency', 'vendor_name', 'buyer_name', 'vendor_trn', 'buyer_trn',
                'subtotal', 'vat_amount', 'total_amount', 'discount_amount', 'reference_invoice_number', 'settles_invoice_number',
                'bank_account', 'payment_method', 'vendor_gstin', 'buyer_gstin', 'gst_amount', 'cgst_amount', 'sgst_amount',
                'vendor_address','buyer_address','vendor_city','buyer_city','vendor_country','buyer_country'):
        if expected.get('document_type')=='manufacturing_work_order' and key in ('subtotal','vat_amount','total_amount'):continue
        if expected.get(key) is not None: check(key, expected[key], actual.get(key))
    for field in ('manufacturing_inputs','manufacturing_outputs','settlement_allocations','additional_charges'):
        if expected.get(field):
            wanted=expected[field];found=actual.get(field) or []
            check(field+'.count',len(wanted),len(found))
            for i,row in enumerate(wanted):
                for k,v in row.items():
                    if v is not None:check(f'{field}.{i}.{k}',v,(found[i] if i<len(found) else {}).get(k))
    if expected.get('line_items'):
        check('line_count', len(expected['line_items']), len(actual.get('line_items') or []))
        for i, line in enumerate(expected['line_items']):
            found = (actual.get('line_items') or [])[i] if i < len(actual.get('line_items') or []) else {}
            for key in ('description', 'quantity', 'unit', 'unit_price', 'discount_amount', 'amount','vat_rate','cost_centre','godown','batch'):
                if line.get(key) is not None:
                    value = line[key]
                    # The extraction contract stores net line amounts even
                    # when the independently authored source prints gross.
                    if key == 'amount' and expected.get('price_includes_vat'):
                        value = float(Decimal(str(value))/(1+Decimal(str(expected['vat_rate']))/100))
                    check(f'line_items.{i}.{key}', value, found.get(key))
    if expected.get('journal_entries'):
        check('journal_entry_count', len(expected['journal_entries']), len(actual.get('journal_entries') or []))
        for i, entry in enumerate(expected['journal_entries']):
            found = (actual.get('journal_entries') or [])[i] if i < len(actual.get('journal_entries') or []) else {}
            for key in ('ledger_name', 'debit', 'credit'):
                check(f'journal_entries.{i}.{key}', entry[key], found.get(key) or (0 if key in ('debit','credit') else ''))
    return results


def replay(case, raw, source):
    from app.services.party_resolution import classify_invoice_direction
    from app.services.credit_note_reference import normalize_credit_reference
    from app.services.ai_extraction_service import suggest_voucher_entries
    data = normalize_credit_reference(classify_invoice_direction({**copy.deepcopy(raw), 'source_text': source}, case['company_trn'], case['company']))
    from app.services.accounting_pipeline import source_kind, SUPPORTING
    if source_kind(data) in SUPPORTING:
        return dict(supporting=True, needs_review=False, data=data)
    # A known expense mapping is a separate, explicitly reviewed company setup
    # input. It is never injected into the AI request or field comparison.
    if case.get('expense_ledger'): data['default_expense_ledger'] = case['expense_ledger']
    try:
        result = suggest_voucher_entries(data, case['company'])
        return dict(needs_review=bool(result.get('needs_review')), reason=result.get('review_reason'),
                    voucher_type=result.get('voucher_type'), stock_count=len(result.get('stock_items') or []),
                    entries=result.get('entries') or [], data=data)
    except Exception as exc:
        return dict(error=type(exc).__name__, reason=str(exc)[:500], data=data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, default=Path('tests/fixtures/common_bookkeeping.json'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--replay', action='store_true')
    parser.add_argument('--limit', type=int, default=60)
    parser.add_argument('--token-budget', type=int, default=500000)
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding='utf-8'))['cases'][:args.limit]
    args.output.mkdir(parents=True, exist_ok=True)
    pdfs = args.output/'documents'; pdfs.mkdir(exist_ok=True)
    cache = args.output/'raw'; cache.mkdir(exist_ok=True)
    results, tokens = [], 0
    for i, case in enumerate(cases):
        path = pdfs/(case['id']+'.pdf')
        if not path.exists(): generate(case, path, i)
        if not (args.live or args.replay): continue
        rawpath = cache/(case['id']+'.json')
        if rawpath.exists():
            saved = json.loads(rawpath.read_text(encoding='utf-8')); raw = saved['data']
        elif args.live:
            if tokens >= args.token_budget: break
            from app.services import ai_extraction_service as ai
            ai.client = ai.client.with_options(timeout=90, max_retries=0)
            usage = [0,0]
            try:
                raw = ai.measure_extraction(ai.extract_document, str(path), usage)
            except Exception as exc:
                # Authentication failures must not print credentials from SDK errors.
                print(json.dumps(dict(case=case['id'], ai_error=type(exc).__name__, status=getattr(exc,'status_code',None))), flush=True)
                if getattr(exc,'status_code',None) in (401,403) or not results: break
                continue
            tokens += sum(usage)
            saved = dict(data=raw, tokens=usage, model='gpt-4o', source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), prompt_sha256=hashlib.sha256(ai.EXTRACTION_PROMPT.encode()).hexdigest())
            rawpath.write_text(json.dumps(saved,indent=2),encoding='utf-8')
        else: continue
        import fitz
        with fitz.open(path) as doc: source = '\n'.join(p.get_text() for p in doc)
        results.append(dict(case=case['id'], expected=case['expect'], fields=field_checks(case['data'], raw), workflow=replay(case,raw,source)))
        (args.output/'results.json').write_text(json.dumps(results,indent=2,default=str),encoding='utf-8')
        print(json.dumps(dict(case=case['id'], checked=len(results[-1]['fields']), mismatches=sum(not f['matched'] for f in results[-1]['fields']), expected=case['expect'], workflow={k:v for k,v in results[-1]['workflow'].items() if k not in ('data','entries')}, tokens_this_run=tokens)),flush=True)
    print(json.dumps(dict(generated=len(cases),benchmarked=len(results),tokens_this_run=tokens)),flush=True)


if __name__ == '__main__': main()
