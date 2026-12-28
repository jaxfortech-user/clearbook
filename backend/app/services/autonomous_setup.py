"""Bounded, revocable authorization for repeat ledger creation."""
import csv
import io
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from fastapi import HTTPException
from sqlalchemy import select
from app.models.automation_grant import AutomationGrant
from app.models.company_policy import CompanyPolicy
from app.services.linked_tally import inventory_key

SAFE_GROUPS = {"Direct Expenses","Indirect Expenses","Direct Incomes","Indirect Incomes",
               "Sales Accounts","Purchase Accounts","Duties & Taxes"}
FUTURE_GROUPS = SAFE_GROUPS - {"Duties & Taxes"}


def authorized(row, specs):
    """A group grant covers future names only after the same evidence checks."""
    return any(s.get("group") == row.get("group") and
               (s.get("future") is True and s["group"] in FUTURE_GROUPS or
                not s.get("future") and s.get("name") == row.get("name")) for s in specs)


def eligible_party(row, specs):
    data=row.get("data") or {}
    kind=data.get("kind")
    prefix="vendor" if kind=="supplier" else "buyer"
    proof={e.get("field") for e in row.get("evidence") or [] if e.get("text") and
           isinstance(e.get("confidence"),(int,float)) and e["confidence"]>=85}
    return (kind in ("customer","supplier") and any(s.get("party_kind")==kind and s.get("future") is True for s in specs)
            and row.get("selected") and not row.get("existing") and not row.get("conflict")
            and not row.get("missing") and not row.get("review_reasons") and row.get("source_count",0)>0
            and (row.get("evidence_score") or 0)>=85 and (row.get("confidence") or 0)>=85
            and re.fullmatch(r"[0-9]{15}",str(data.get("trn") or "")) is not None
            and all(data.get(k) for k in ("name","address","city","country"))
            and {prefix+"_name",prefix+"_trn"}<=proof)


async def policy_for(db, client, guid):
    return (await db.execute(select(CompanyPolicy).filter_by(tenant_id=client.tenant_id,
        client_id=client.id,company_guid=guid))).scalar_one_or_none()


def eligible(row, policy):
    # A filled-in bank or tax account is for a reviewer to approve, never for a grant.
    if row.get("prefilled"):
        return False
    if (not row.get("selected") or row.get("action") != "Create"
            or row.get("group") not in SAFE_GROUPS or row.get("source") in (None,"Starter suggestion")
            or row.get("review_reasons") or not row.get("sources") or not row.get("name")
            or not row.get("source_count") or (row.get("evidence_score") or 0)<85):
        return False
    if row["group"] == "Duties & Taxes":
        import re
        match = re.fullmatch(r"(Input|Output) VAT (\d+(?:\.\d+)?)%",row["name"],re.I)
        try:
            return bool(match and policy.get("tax_registered") is True and policy.get("vat_rate") is not None
                        and Decimal(match[2]) == Decimal(str(policy["vat_rate"])))
        except (InvalidOperation, ValueError):
            return False
    return True


def spec(row):
    return {"name":row["name"],"group":row["group"]}


def chart_csv(rows):
    out=io.StringIO()
    writer=csv.writer(out)
    writer.writerow(["Ledger name","Group","Opening AED","Bill-wise"])
    for row in rows:
        writer.writerow([row["name"],row["group"],"0","No"])
    return out.getvalue()


async def valid_grant(db, client, grant_id=None, revision=None):
    guid=(client.tally_setup or {}).get("company_guid")
    if not guid:
        return None
    row=(await db.execute(select(AutomationGrant).filter_by(tenant_id=client.tenant_id,
        client_id=client.id,company_guid=guid))).scalar_one_or_none()
    policy=await policy_for(db,client,guid)
    if (not row or not row.active or row.expires_at<=datetime.utcnow() or not policy
        or row.policy_revision!=policy.revision or (grant_id and row.id!=grant_id)
        or (revision is not None and row.revision!=revision)):
        return None
    return row


async def assert_authority(db, client, user, authority):
    grant=await valid_grant(db,client,authority["id"],authority["revision"])
    if not grant or grant.actor_id!=user.id or not user.is_active or user.role!="ca_admin" or user.tenant_id!=client.tenant_id:
        raise HTTPException(409,"Automatic setup authorization expired or changed. Review the setup again.")
    from app.services.autonomous_policy import check_live_policy
    policy=await policy_for(db,client,grant.company_guid)
    await check_live_policy(client,policy.policy)
    return grant


async def run_automatic(db, work, user):
    from app.models.client import Client
    from app.api.v1.company_setup import GeneratedSelection, generated_import_internal
    from app.services.master_proposals import generate
    client=(await db.execute(select(Client).filter_by(id=work.client_id,tenant_id=work.tenant_id)
                             .with_for_update())).scalar_one_or_none()
    if not client or not client.is_active:
        return {"state":"done","message":"Company inactive."}
    from app.services.master_workflow import work_query, ACTIVE
    from app.models.accounting_work import AccountingJob
    active=(await db.execute(work_query(client,"master_setup").where(
        AccountingJob.state.in_(ACTIVE)))).scalar_one_or_none()
    if active:
        return {"state":"retry","contention":True,"message":"Waiting for the current master setup."}
    grant=await valid_grant(db,client)
    if not grant:
        return {"state":"done","message":"No current authorization."}
    from app.models.user import User
    actor=(await db.execute(select(User).filter_by(id=grant.actor_id))).scalar_one_or_none()
    if not actor:
        return {"state":"needs_attention","message":"Authorization owner unavailable."}
    authority={"id":grant.id,"revision":grant.revision}
    await assert_authority(db,client,actor,authority)
    policy=await policy_for(db,client,(client.tally_setup or {}).get("company_guid"))
    result, *_=await generate(db,client,actor)
    rows=[r for r in result["ledgers"] if eligible(r,policy.policy) and r["action"]=="Create"
          and authorized(r,grant.specs)]
    parties=[r["data"] for r in result["parties"] if eligible_party(r,grant.specs)]
    if not rows and not parties:
        return {"state":"done","message":"No eligible authorized master changes."}
    body=GeneratedSelection(unified=True,generation_key=result["generation_key"],parties=parties,items=[],
                            ledger_csv=chart_csv(rows) if rows else None)
    preview=await generated_import_internal(client.id,body,db,actor,authority)
    body.review_key=preview["review_key"]
    await generated_import_internal(client.id,body,db,actor,authority)
    return {"state":"done","message":f"Queued {len(rows)} ledgers and {len(parties)} parties."}

def enforce_policy(policy, data, terms=None):
    """Check explicit source facts against approved settings without inventing tax treatment."""
    if not policy:
        return
    from app.services.extended_accounting import money
    currency=data.get("currency")
    if currency and policy.get("currency") and str(currency).upper()!=policy["currency"]:
        reviewed_fx=(terms and getattr(terms,"source_currency",None)==str(currency).upper()
                     and policy["currency"]=="AED" and getattr(terms,"rate_evidence",None)
                     and getattr(terms,"rate_date",None) and getattr(terms,"aed_per_unit",0)>0)
        if not reviewed_fx:
            raise HTTPException(422,"Document currency conflicts with the approved company policy.")
    tax=data.get("vat_amount")
    try:
        has_tax=tax is not None and money(tax)!=0
        if has_tax and policy.get("tax_registered") is not True:
            raise HTTPException(422,"Verify company tax registration before preparing this document.")
        rate=data.get("vat_rate")
        treatment=getattr(terms,"tax_treatment","standard")
        if rate is not None and treatment=="standard" and policy.get("vat_rate") is not None:
            if money(rate)!=money(policy["vat_rate"]):
                raise HTTPException(422,"The source tax rate differs from the approved company rate.")
    except (ValueError,ArithmeticError):
        raise HTTPException(422,"Check the source tax amounts.")
    if policy.get("inventory_tracking") is False:
        from app.services.line_classification import line_kind
        if any(isinstance(line,dict) and line_kind(line)=="stock" for line in data.get("line_items") or []):
            raise HTTPException(422,"Stock lines conflict with the approved non-inventory policy.")
    threshold=policy.get("capitalization_threshold")
    treatment=getattr(terms,"asset_treatment",None)
    if threshold is not None and treatment and len(data.get("line_items") or [])==1:
        line=data["line_items"][0]
        amount=line.get("net_amount",line.get("amount"))
        if amount is not None:
            try:
                value=money(amount)
                if currency and str(currency).upper()!=policy.get("currency"):
                    value*=money(terms.aed_per_unit)
                expected="capitalize" if value>=money(threshold) else "expense"
            except (ValueError,ArithmeticError):
                raise HTTPException(422,"Verify the asset amount against the capitalization policy.")
            if treatment!=expected:
                raise HTTPException(422,"Asset treatment conflicts with the approved threshold. Review the policy or source.")
    

async def check_document_policy(db,client,doc):
    guid=(getattr(client,"tally_setup",None) or {}).get("company_guid")
    if not guid:
        return
    policy=await policy_for(db,client,guid)
    from app.services.autonomous_policy import suggestions, conflicts, effective_policy
    facts=suggestions(client)
    approved=policy.policy if policy else {}
    if conflicts(approved,facts):
        raise HTTPException(409,"Tally settings conflict with the approved company policy. Review the policy.")
    from app.services.extended_accounting import reviewed_terms
    enforce_policy(effective_policy(approved,facts),doc.extracted_data or {},reviewed_terms(doc,client))
