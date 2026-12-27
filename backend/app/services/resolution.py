"""Company-scoped views for matching. Never modify an original or sign a review."""
from types import SimpleNamespace
import re

from app.services.party_resolution import (
    LABEL_WORDS, TRN_RE, _labelled_blocks, canonical_digits, digits, looks_like_address,
)


def invalid_party(name):
    value = " ".join(str(name or "").casefold().split()).strip(" :")
    return (not value or value in LABEL_WORDS or looks_like_address(value)
            or bool(re.fullmatch(r"(from\s*/\s*issuer|to\s*/\s*recipient|bill\s+to|trn\s*:?\s*\d+)", value)))


def printed_pair(text):
    """Require two independently labelled, distinct tax identities."""
    text = canonical_digits(text)
    if len(TRN_RE.findall(text)) != 2:
        return None
    rows = _labelled_blocks([v.strip() for v in text.splitlines() if v.strip()])
    if (len(rows)!=2 or {r["kind"] for r in rows}!={"party","buyer"}
            or len({r["trn"] for r in rows})!=2 or any(invalid_party(r["name"]) for r in rows)
            or rows[0]["name"].casefold()==rows[1]["name"].casefold()):
        return None
    return {r["trn"]:r["name"] for r in rows}


def recover_names(data, company):
    from app.services.source_recovery import _record
    from app.services.source_decisions import usable
    if (not usable(data)
            or data.get("corrected_fields") or data.get("trn_review")):
        return data
    ids = {s:digits(data.get(s+"_trn")) for s in ("buyer","vendor")}
    if len(set(ids.values()))!=2 or digits(company) not in ids.values():
        return data
    names = printed_pair(data.get("source_text") or "")
    if not names or set(names)!=set(ids.values()):
        return data
    updates = {s+"_name":names[t] for s,t in ids.items() if invalid_party(data.get(s+"_name"))}
    return _record(data,updates,"Printed party name next to matching tax ID in two labelled blocks")


def printed_journal(data):
    """Use the existing full-table verifier before exposing a bank leg."""
    from app.services.source_decisions import journal_proof, amount
    from app.services.source_recovery import _record
    if data.get("journal_entries"):
        return data
    lines=[s.strip() for s in data["source_text"].splitlines() if s.strip()]
    for i,line in enumerate(lines[:-2]):
        if line.casefold()!="ledger":
            continue
        entries=[]
        for j in range(i+3,len(lines)-2,3):
            name,left,right=lines[j:j+3]
            values=["0" if v in ("-","–","—") else v.replace(",","") for v in (left,right)]
            if any(amount(v) is None for v in values):
                break
            entries.append(dict(ledger_name=name,debit=values[0],credit=values[1]))
        if entries and journal_proof({**data,"journal_entries":entries}):
            return _record(data,{"journal_entries":entries},"Complete balanced printed ledger table")
    return data


def printed_details(data,kind):
    from app.services.source_decisions import usable
    from app.services.source_recovery import _record, recover_statement
    from app.services.batch_review import CREDITS, PAYMENTS, REFS, _key
    if not usable(data):
        return data
    if kind=="bank_statement":
        return recover_statement(data)
    if kind=="journal_voucher":
        return printed_journal(data)
    if kind in {"contra_voucher","bank_charges_voucher"}:
        from app.services.source_decisions import account_table
        return account_table(data)
    text=data["source_text"]
    if kind in CREDITS:
        pattern=r"(?im)^[ \t]*original(?:[ \t]+invoice)?[ \t]*[:#]?[ \t]+([\w/-]*\d[\w/-]*)(?=[ \t]*(?:[|.]|$))"
        refs=re.findall(pattern,text)
        if len(refs)==1:
            existing={_key(data.get(k)) for k in REFS}-{""}
            if existing and existing!={_key(refs[0])}:
                return {**data,"resolution_hold":"Printed credit reference conflicts with the saved invoice reference."}
            data=_record(data,{"reference_invoice_number":refs[0]},"Printed original invoice reference")
    if kind in PAYMENTS:
        accounts=re.findall(r"(?im)(?:^|\.[ \t]+)Account[ \t]*:[ \t]*([^\r\n]+)",text)
        if len(accounts)==1 and not data.get("bank_account") and not data.get("cash_account"):
            data=_record(data,{"bank_account":accounts[0].strip()},"Printed payment account")
    return data


def company_view(doc, company):
    from app.services.batch_review import _doc_data, _type, _key
    from app.services.source_recovery import recover_payment, recover_tax
    data = _doc_data(doc)
    ours = digits(company)
    if not data:
        return doc
    from app.services.source_decisions import usable
    if (usable(data) and not getattr(doc,"corrections",None) and not data.get("_reviewed_tax")
            and not data.get("_reviewed_allocations")):
        data = printed_details(data,_type(doc))
        data = recover_tax(recover_names(data,ours),ours)
        if not getattr(doc,"declared_side",None):
            data = recover_payment(data,ours)
    def projected(fields):
        return SimpleNamespace(**{k:getattr(doc,k,None) for k in
            ("id","file_name","document_type","declared_side","status","tenant_id","client_id","corrections")},
            extracted_data=fields)
    view = projected(data)
    kind = _type(view)
    if len(ours)!=15:
        return view
    if kind=="petty_cash" and data.get("petty_cash_verified") and data.get("settles_invoice_number"):
        data = {**data,"document_type":"payment_voucher"}
    ids = {s:digits(data.get(s+"_trn")) for s in ("buyer","vendor")}
    if all(len(v)==15 for v in ids.values()) and (ours not in ids.values() or len(set(ids.values()))!=2):
        return projected({**data,"resolution_hold":"The two tax IDs do not identify one company and one counterparty."})
    if len(set(ids.values()))!=2 or ours not in ids.values() or not all(len(v)==15 for v in ids.values()):
        return projected(data)
    side = next(s for s,t in ids.items() if t!=ours)
    other, name = ids[side],data.get(side+"_name")
    if data.get("trn_review") or data.get("source_evidence_review") or invalid_party(name):
        return projected({**data,"resolution_hold":"Verify the counterparty name and tax ID against the original."})
    if (data.get("party_trn") and digits(data["party_trn"])!=other or
            data.get("party_name") and _key(data["party_name"])!=_key(name)):
        return projected({**data,"resolution_hold":"Explicit counterparty differs from the external tax identity."})
    if kind in {"our_credit_note","supplier_credit_note","purchase_invoice","sales_invoice"}:
        expected = "vendor" if kind in {"supplier_credit_note","purchase_invoice"} else "buyer"
        if side!=expected:
            return projected({**data,"resolution_hold":"Company tax identity conflicts with the declared transaction direction."})
    if kind in {"credit_note","invoice","tax_invoice"} and not view.declared_side and not data.get("verified_declared_side"):
        if data.get("source_text_method")=="pdf_text" and printed_pair(data.get("source_text") or ""):
            from app.services.party_resolution import resolve_side
            role = resolve_side(data["source_text"],ours)
            if role.get("counterparty_trn")==other and role.get("role")==("buyer" if side=="vendor" else "issuer"):
                pair = ("supplier_credit_note","our_credit_note") if kind=="credit_note" else ("purchase_invoice","sales_invoice")
                data = {**data,"document_type":pair[side=="buyer"]}
    return projected({**data,"party_name":name,"party_trn":other,"resolved_party_field":side+"_trn"})
