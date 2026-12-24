"""Fresh AI measurement on one independently authored synthetic bank PDF."""
import json
from pathlib import Path
from app.services import ai_extraction_service as ai
root=Path('../output/pdf/common-bookkeeping-live');out=root/'bank-ai.json'
if not out.exists():
    ai.client=ai.client.with_options(timeout=90,max_retries=0)
    tokens=[0,0]
    data=ai.measure_extraction(ai.extract_bank_statement,str(root/'bank-statement.pdf'),tokens)
    out.write_text(json.dumps(dict(data=data,tokens=tokens),indent=2))
data=json.loads(out.read_text())['data'];gold=json.loads((root/'bank-gold.json').read_text())
checks=[]
for k,v in gold.items():
    if k!='transactions':checks.append(dict(field=k,expected=v,actual=data.get(k),matched=data.get(k)==v))
checks.append(dict(field='row_count',expected=5,actual=len(data.get('transactions',[])),matched=len(data.get('transactions',[]))==5))
for i,row in enumerate(gold['transactions']):
    for k,v in row.items():
        actual=(data.get('transactions',[])[i] if i<len(data.get('transactions',[])) else {}).get(k)
        checks.append(dict(field=f'transactions.{i}.{k}',expected=v,actual=actual,matched=actual==v))
(root/'bank-field-results.json').write_text(json.dumps(checks,indent=2))
print('Bank statement',sum(x['matched'] for x in checks),'/',len(checks),'checks matched')
