"""Independent acceptance assertions against exported native Tally rows.

Amounts below are authored test expectations, not generated accounting context.
No network access and no native writes.
"""
import json,argparse
from decimal import Decimal as D
from pathlib import Path
from xml.etree import ElementTree as ET

def verify(root):
 scope=json.loads((root/'scope.json').read_text());prefix=scope['run_id']
 results=json.loads((root/'native-post-results.json').read_text());native=json.loads((root/'native-current.json').read_text())
 by={r['case']:r for r in results};checks=[]
 def entries(name):
  proof=by[name];assert proof.get('verified'),proof
  node=ET.fromstring(native[proof['native_id']]);rows=node.findall('ALLLEDGERENTRIES.LIST') or node.findall('LEDGERENTRIES.LIST')
  out={}
  for row in rows:
   ledger=row.findtext('LEDGERNAME');out[ledger]=out.get(ledger,D(0))+D(row.findtext('AMOUNT'))
  return out
 def check(name,expected):
  actual=entries(name)
  assert sum(actual.values())==0,(name,'unbalanced',actual)
  for account,amount in expected.items():assert actual.get(account)==D(str(amount)),(name,account,actual,expected)
  checks.append(name)
 customer=prefix+' Customer LLC';supplier=prefix+' Supplier LLC';bank=prefix+' Operating Bank';gain=prefix+' FX Gain';loss=prefix+' FX Loss'
 check('usd_sale',{customer:'-385.61','Output VAT 5.00%':'18.36'})
 check('usd_partial_receipt',{customer:'73.45',bank:'-74',gain:'.55'})
 check('usd_final_receipt',{customer:'312.16',bank:'-310.25',loss:'-1.91'})
 check('usd_purchase',{supplier:'385.61','Input VAT 5.00%':'-18.36'})
 check('usd_partial_payment',{supplier:'-73.45',bank:'74',loss:'-.55'})
 check('usd_final_payment',{supplier:'-312.16',bank:'310.25',gain:'1.91'})
 check('reverse_charge',{supplier:'100','Input VAT 5.00%':'-5','Output VAT 5.00%':'5'})
 check('reverse_charge_partial',{supplier:'100','Input VAT 5.00%':'-2.5','Output VAT 5.00%':'5',prefix+' Nonrecoverable VAT':'-2.5'})
 check('import_goods',{supplier:'105','Input VAT 5.00%':'-5.25','Output VAT 5.00%':'5.25'})
 check('customer_partial_return_one',{customer:'10.5','Output VAT 5.00%':'-.5'})
 check('customer_partial_return_two',{customer:'10.5','Output VAT 5.00%':'-.5'})
 check('supplier_partial_return',{supplier:'-3.15','Input VAT 5.00%':'.15'})
 check('combined_payment',{supplier:'-100',bank:'100'})
 check('header_discount',{customer:'-89.25','Output VAT 5.00%':'4.25'})
 check('retention_invoice',{customer:'-95',prefix+' Retention Receivable':'-10','Output VAT 5.00%':'5'})
 check('retention_release',{customer:'-10',prefix+' Retention Receivable':'10'})
 check('tax_advance_application',{customer:'105',prefix+' Customer Advances':'-100','Output VAT 5.00%':'-5'})
 total={}
 for name in by:
  for ledger,amount in entries(name).items():total[ledger]=total.get(ledger,D(0))+amount
 assert total[bank]==D('-55'),total[bank]
 assert total[prefix+' Customer Advances']==0,total
 assert total[prefix+' Retention Receivable']==0,total
 preserve=json.loads((root/'native-preservation-results.json').read_text())
 expected={prefix+' Inventory A':D(17),prefix+' Inventory B':D(20),prefix+' Assembly Kit':D(1),prefix+' Recoverable Scrap':D(1)}
 assert {k:D(v) for k,v in preserve['stock_actual'].items()}==expected
 bills={b['reference']:b for b in preserve['bills']}
 for ref,amount in [('SUPPLIER_INVOICE_ONE',65),('SUPPLIER_INVOICE_TWO',150),('DEPOSIT_FINAL_INVOICE',55),('TAX_ADVANCE_FINAL_INVOICE',105),('RETENTION_RELEASE',10)]:
  assert D(bills[prefix+'-'+ref]['outstanding'])==amount,(ref,bills)
 for ref in ('USD_SALE','USD_PURCHASE'):
  assert D(bills[prefix+'-'+ref]['foreign_outstanding'])==0 and D(bills[prefix+'-'+ref]['outstanding'])==0
 result=dict(independent_native_case_checks=checks,bank_net_debit_aed='55',customer_advances_balance='0',retention_balance='0',
  stock_balances={k:str(v) for k,v in expected.items()},bills_checked=7,passed=True)
 (root/'independent-balances.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('root',type=Path);verify(p.parse_args().root)
