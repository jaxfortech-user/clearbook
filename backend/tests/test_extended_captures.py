"""Offline regressions using real captured outputs; these are not fresh AI measurements."""
import json,copy,unittest
from pathlib import Path
from app.services.ai_extraction_service import finish_extraction
from app.services.party_resolution import classify_invoice_direction
from app.services.extended_accounting import AccountingTerms,prepare_source,finish_suggestion
from app.services.ai_extraction_service import suggest_voucher_entries

ROOT=Path(__file__).parent/'fixtures'
CAPTURES=json.loads((ROOT/'extended_ai_captures.json').read_text(encoding='utf-8'))
CASES=json.loads((ROOT/'extended_bookkeeping.json').read_text(encoding='utf-8'))['cases']
TERMS=json.loads((ROOT/'extended_reviewed_terms.json').read_text(encoding='utf-8'))
class ExtendedCaptureTests(unittest.TestCase):
 def test_large_invoice_retains_every_row_and_page_group(self):
  raw=CAPTURES['large_nine_page_service']['data']
  self.assertEqual(len(raw['line_items']),36)
  self.assertEqual(raw['page_groups'],[[1,8],[9,9]])
  self.assertTrue(raw['extraction_coverage']['complete'])
  self.assertEqual(raw['total_amount'],378)
 def test_bilingual_source_resolves_from_independent_text(self):
  c=next(c for c in CASES if c['id']=='synthetic_bilingual_arabic');saved=CAPTURES[c['id']]
  result=classify_invoice_direction({**saved['data'],'source_text':saved['source_text']},c['company_trn'],c['company'])
  self.assertEqual(result['verified_declared_side'],'our_sales_invoice')
  self.assertEqual(result['buyer_name'],'CBX-C038E8FE Customer LLC')
 def test_manufacturing_extraction_retains_both_sides(self):
  for name in ('assemble_kit','disassemble_kit','manufacture_with_scrap'):
   with self.subTest(name=name):
    raw=CAPTURES[name]['data'];gold=next(c['data'] for c in CASES if c['id']==name)
    self.assertEqual(raw['document_type'],'manufacturing_work_order')
    for side in ('manufacturing_inputs','manufacturing_outputs'):
     self.assertEqual([(r['name'],r['quantity'],r['unit'],r['value']) for r in raw[side]],[(r['name'],r['quantity'],r['unit'],r['value']) for r in gold[side]])
 def test_reviewed_financial_calculations_are_balanced_for_each_company(self):
  # Company name/TRN varies while reviewed numerical treatment stays identical.
  for name in ('usd_sale','usd_purchase','reverse_charge','reverse_charge_partial','landed_purchase','import_goods','retention_invoice','header_discount','exempt_service'):
   case=next(c for c in CASES if c['id']==name);saved=CAPTURES[name]
   for company,trn in [('Company Alpha LLC','100000000000101'),('Company Beta LLC','100000000000102')]:
    with self.subTest(name=name,company=company):
     data=copy.deepcopy(saved['data']);source=saved['source_text'].replace(case['company'],company).replace(case['company_trn'],trn)
     data['source_text']=source;data=classify_invoice_direction(data,trn,company)
     converted,context=prepare_source(data,AccountingTerms.model_validate(TERMS[name]))
     suggestion=finish_suggestion(suggest_voucher_entries(converted,company),converted,AccountingTerms.model_validate(TERMS[name]),context)
     self.assertFalse(suggestion.get('needs_review'),suggestion)
     self.assertEqual(round(sum(r['amount'] for r in suggestion['entries'] if r['is_debit']),2),round(sum(r['amount'] for r in suggestion['entries'] if not r['is_debit']),2))
if __name__=='__main__':unittest.main()
