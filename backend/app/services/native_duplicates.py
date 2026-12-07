"""Read-only duplicate checks against the connected company's existing books."""
import re
from datetime import date
from xml.sax.saxutils import escape
from fastapi import HTTPException
from app.core.tally_routing import route_tally_xml
from app.services.linked_tally import xml_root,txt,inventory_key,TallyGateway

KINDS={'sales','purchase','credit note','debit note','payment','receipt','contra','journal',
    'delivery note','receipt note','rejections in','rejections out','stock journal','physical stock',
    'sales order','purchase order','memorandum','reversing journal'}

def duplicate_query(company,reference,first,last):
    # Document identifiers are data, never executable TDL. Ambiguous syntax
    # requires manual review rather than guessing a TDL string escape sequence.
    if not re.fullmatch(r"[\w /.,&()'#:+=-]{1,120}",reference):
        raise HTTPException(422,'This document reference needs a reviewed Tally duplicate check before automated posting')
    literal=reference.upper()
    formula=f'((($$Upper:$Reference) = "{literal}") OR (($$Upper:$VoucherNumber) = "{literal}")) AND $Date >= ##SVFromDate AND $Date <= ##SVToDate'
    return (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>'
        '<ID>CBExactPaperReference</ID></HEADER><BODY><DESC><STATICVARIABLES>'
        f'<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY><SVFROMDATE>{first}</SVFROMDATE><SVTODATE>{last}</SVTODATE>'
        '<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE>'
        '<COLLECTION NAME="CBExactPaperReference"><TYPE>Voucher</TYPE>'
        '<FETCH>Date,VoucherTypeName,Reference,PartyLedgerName,VoucherNumber,MasterID,GUID,RemoteID,IsCancelled</FETCH>'
        '<FILTER>CBPaperReferenceFilter</FILTER></COLLECTION>'
        f'<SYSTEM TYPE="Formulae" NAME="CBPaperReferenceFilter">{escape(formula)}</SYSTEM>'
        '</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>')

async def find_native_duplicates(client,voucher,company_node=None,*,for_recovery=False):
    financial=voucher.voucher_type in ('Sales','Purchase','Credit Note','Debit Note')
    if not (financial or for_recovery) or not voucher.bill_ref: return []
    first=company_node.findtext('BOOKSFROM') if company_node is not None else None
    first=first if re.fullmatch(r'\d{8}',first or '') else '19000101'
    last=f'{max(date.today().year,voucher.voucher_date.year):04}1231'
    response=await route_tally_xml(client,duplicate_query(client.tally_company,str(voucher.bill_ref).strip(),first,last))
    root=xml_root(response)
    if next(root.iter('COLLECTION'),None) is None:
        raise HTTPException(503,'Tally duplicate checking is unavailable. No new entry was sent.')
    candidates=[]
    for row in root.iter('VOUCHER'):
        if txt(row,'ISCANCELLED').casefold()=='yes': continue
        if financial and inventory_key(txt(row,'PARTYLEDGERNAME'))!=inventory_key(voucher.party_name): continue
        refs={txt(row,field).strip().casefold() for field in ('REFERENCE','VOUCHERNUMBER')}
        if str(voucher.bill_ref).strip().casefold() in refs: candidates.append(row)
    unknown=[row for row in candidates if txt(row,'VOUCHERTYPENAME').casefold() not in KINDS]
    parents={}
    if unknown:
        gateway=TallyGateway(client,client.tally_company,voucher.voucher_date,voucher.voucher_date)
        types=await gateway.collection('DuplicateVoucherTypes','VoucherType',['Name','Parent'])
        parents={inventory_key(txt(row,'NAME') or row.get('NAME')):inventory_key(txt(row,'PARENT')) for row in types}
    result=[]
    for row in candidates:
        kind=inventory_key(txt(row,'VOUCHERTYPENAME')); seen=set()
        while kind not in KINDS and kind in parents and kind not in seen:
            seen.add(kind); kind=parents[kind]
        if kind not in KINDS:
            raise HTTPException(422,'A matching Tally reference uses an unverified voucher type. Review the existing entry before posting.')
        if kind!=voucher.voucher_type.casefold(): continue
        # A purchase's supplier reference is different from Tally's internal
        # sequence number. Do not mistake voucher 17 for supplier invoice 17
        # when that voucher explicitly carries a different supplier reference.
        if kind in ('purchase','debit note') and txt(row,'REFERENCE').strip() and txt(row,'REFERENCE').strip().casefold()!=str(voucher.bill_ref).strip().casefold():
            continue
        master=txt(row,'MASTERID')
        if not master.isdigit(): raise HTTPException(503,'Tally did not return a verifiable duplicate entry identity')
        result.append({'master_id':master,'number':txt(row,'VOUCHERNUMBER'),'date':txt(row,'DATE'),
            'ours':str(voucher.id) in (row.get('REMOTEID'),txt(row,'REMOTEID'),txt(row,'GUID'))})
    return result
