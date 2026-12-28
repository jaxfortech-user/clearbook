"""Client-specific, create-only ledger onboarding with live read-back."""
import csv
import hashlib
import io
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.tally_routing import route_tally_xml
from app.models.ledger import Ledger
from app.models.tally_setup_job import TallySetupJob
from app.services.audit_service import log
from app.services.company_setup import job_dict
from app.services.linked_tally import TallyGateway, company_post_lock, inventory_key, txt, xml_root
from app.services.trading_details import require_xml_text

PARTIES = {"Sundry Debtors", "Sundry Creditors"}
GROUPS = PARTIES | {"Bank Accounts", "Cash-in-Hand", "Capital Account", "Fixed Assets",
    "Current Assets", "Current Liabilities", "Sales Accounts", "Purchase Accounts",
    "Indirect Expenses", "Direct Expenses", "Indirect Incomes", "Direct Incomes",
    "Loans (Liability)", "Duties & Taxes", "Provisions"}
HEADERS = ["Ledger name", "Group", "Opening AED", "Bill-wise"]


def parse_chart(source):
    if len(source.encode()) > 1_000_000:
        raise HTTPException(413, "Use a ledger CSV under 1 MB")
    reader = csv.reader(io.StringIO(source.removeprefix("\ufeff")), strict=True)
    rows, seen = [], set()
    try:
        if next(reader, []) != HEADERS:
            raise HTTPException(422, "Expected CSV headings: " + ", ".join(HEADERS))
        for fields in reader:
            if not fields:
                continue
            if len(fields) != 4 or len(rows) >= 500:
                raise ValueError("Expected four columns and at most 500 ledgers")
            name, group, opening, bills = [x.strip() for x in fields]
            key = inventory_key(name)
            if not name or len(name) > 255 or any(ord(c) < 32 for c in name) or key in seen:
                raise ValueError("Invalid or duplicate ledger name")
            require_xml_text((name, group))
            seen.add(key)
            if group not in GROUPS:
                raise ValueError(f"Unsupported group {group}")
            if not re.fullmatch(r"0+(\.0+)?", opening):
                raise ValueError("Only zero openings are supported. Use the separate opening balance process.")
            if bills.casefold() != ("yes" if group in PARTIES else "no"):
                raise ValueError("Use bill-wise Yes for parties and No for other accounts")
            vat = re.fullmatch(r"(Input|Output) VAT (\d{1,2}(?:\.\d{1,2})?)%", name, re.I)
            if group == "Duties & Taxes" and (not vat or Decimal(vat[2]) <= 0):
                raise ValueError("Specify an explicit Input VAT or Output VAT percentage")
            if group != "Duties & Taxes" and re.match(r"(input|output)\s+vat\b", key):
                raise ValueError("VAT accounts require Duties & Taxes")
            rows.append(dict(name=name, group=group, rate=vat[2] if vat else None))
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, f"Ledger CSV line {reader.line_num}: {exc}") from exc
    if not rows:
        raise HTTPException(422, "The ledger CSV is empty")
    return rows


def check_identity(client, guid):
    if getattr(client, "is_active", True) is False:
        raise HTTPException(409, "Archived clients cannot import ledgers")
    if (not guid or (client.tally_setup or {}).get("company_guid") != guid
            or not client.tally_company or inventory_key(client.name) != inventory_key(client.tally_company)):
        raise HTTPException(409, "Verify the matching client and Tally company in Company Tally setup first")


def guard(client, user, guid):
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "A CA admin must review ledger setup")
    check_identity(client, guid)


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


async def live(client, guid):
    gw = TallyGateway(client, client.tally_company, date.today(), date.today())
    company = await gw.object("Company", client.tally_company, ["Name", "GUID"])
    if txt(company, "GUID") != guid or (company.get("NAME") or txt(company, "NAME")) != client.tally_company:
        raise HTTPException(409, "Connected Tally company identity changed. Check the mapping.")
    nodes = await gw.collection("LedgerSetup", "Ledger", ["Name", "Parent", "OpeningBalance",
                                                        "IsBillWiseOn", "TaxType", "RateOfTaxCalculation", "VATTINNUMBER"])
    result = {}
    for node in nodes:
        name = node.get("NAME") or txt(node, "NAME")
        key = inventory_key(name)
        if not key or key in result or node.tag != "LEDGER":
            raise HTTPException(409, "Tally returned ambiguous ledger records. Check the company chart.")
        result[key] = node
    if "cash" not in result:
        raise HTTPException(409, "Tally did not return a complete ledger list including Cash")
    return result


async def local(db, client, *, lock=True):
    query = select(Ledger).where(Ledger.tenant_id == client.tenant_id,
        Ledger.client_id == client.id, Ledger.is_active.is_(True))
    if lock:
        query = query.with_for_update()
    rows = (await db.execute(query)).scalars().all()
    result = {}
    for row in rows:
        key = inventory_key(row.tally_name)
        if key in result:
            raise HTTPException(409, f"Resolve duplicate local ledger {row.tally_name}")
        result[key] = row
    return result


def provisional_courier(record):
    """Only the old system-generated draft is eligible for reviewed reclassification."""
    return (getattr(record, "description", None) == "Prepared service expense account for verified creation on approved posting"
            and record.tally_name == "Courier Charges" and record.group == "Direct Expenses")


def compare(row, nodes, saved):
    from app.services.source_decisions import equivalent_account, named_cash
    name, group = row["name"], row["group"]
    key = inventory_key(name)
    node, record = nodes.get(key), saved.get(key)
    migration = provisional_courier(record) and name == record.tally_name and group == "Indirect Expenses"
    if record and not migration and (record.tally_name != name or record.group != group):
        return "Conflict", f"Ledger Master has {record.tally_name} under {record.group}"
    if node is None:
        aliases = [r for r in saved.values() if inventory_key(getattr(r,"name",""))==key
                   and inventory_key(r.tally_name)!=key]
        if aliases:
            return "Conflict", "Check the existing company ledger mapping before creating another account."
        if group in PARTIES:
            return "Conflict", "Complete the separate party import first"
        if group == "Cash-in-Hand" and not named_cash(name):
            return "Conflict", "Verify Cash in Tally or specify a separate named cash ledger."
        alias = equivalent_account(name)
        if group in {"Direct Expenses","Indirect Expenses"}:
            from app.services.source_decisions import expense_signature
            signature = expense_signature(name)
            if signature:
                candidates = {k for k,n in nodes.items() if txt(n,"PARENT")==group}
                candidates.update(k for k,r in saved.items() if r.group==group)
                similar = sorted(k for k in candidates if k != key and expense_signature(k)==signature)
                if similar:
                    return "Conflict", "Review similar company accounts under " + group + ": " + ", ".join(similar)
        if any(k != key and equivalent_account(k) == alias for k in nodes.keys() | saved.keys()):
            return "Conflict", "An equivalent ledger already exists. Review the company chart."
        return "Create", ("Review the change from the draft Direct Expenses group to Indirect Expenses" if migration else "Zero opening")
    if (node.get("NAME") or txt(node, "NAME")) != name or txt(node, "PARENT") != group:
        return "Conflict", f"Check Tally spelling and group ({txt(node, 'PARENT')})"
    if group in PARTIES and txt(node, "ISBILLWISEON").lower() != "yes":
        return "Conflict", "Bill-wise tracking is not confirmed"
    if group not in PARTIES and txt(node, "ISBILLWISEON").lower() == "yes":
        return "Conflict", "Unexpected bill-wise tracking"
    if row["rate"]:
        try:
            rate = Decimal(txt(node, "RATEOFTAXCALCULATION").rstrip("% ").strip())
        except InvalidOperation:
            rate = None
        if txt(node, "TAXTYPE").upper() != "VAT" or rate != Decimal(row["rate"]):
            return "Conflict", f"Check Tally duty type VAT and percentage {row['rate']}%"
    opening = txt(node, "OPENINGBALANCE") or "0"
    if not re.fullmatch(r"[+-]?0+(\.0+)?(\s*(Dr|Cr))?", opening, re.I):
        return "Conflict", f"Existing opening {opening} differs from zero and will be preserved"
    return "Verify", "Existing ledger matches"


def plan(client, guid, rows, nodes, saved):
    from app.services.source_decisions import equivalent_account
    from collections import Counter
    counts = Counter(equivalent_account(r["name"]) for r in rows)
    from app.services.source_decisions import expense_signature
    meanings = Counter((r["group"],expense_signature(r["name"])) for r in rows
                       if r["group"] in {"Direct Expenses","Indirect Expenses"} and expense_signature(r["name"]))
    details = []
    for row in rows:
        action, note = compare(row, nodes, saved)
        if action == "Create" and (counts[equivalent_account(row["name"])] > 1 or
                                  meanings[row["group"],expense_signature(row["name"])] > 1):
            action, note = "Conflict", "Select only one equivalent ledger."
        details.append({**row, "action": action, "note": note})
    return dict(kind="ledger_import", client_id=client.id, company=client.tally_company,
                company_guid=guid, rows=details)


def create_xml(company, row):
    from app.api.v1.tally import _create_ledger_xml
    root = ET.fromstring(_create_ledger_xml(company, row["name"], row["group"]))
    ledger = root.find(".//LEDGER")
    ET.SubElement(ledger, "ISBILLWISEON").text = "No"
    if row["rate"]:
        ET.SubElement(ledger, "TAXTYPE").text = "VAT"
        ET.SubElement(ledger, "RATEOFTAXCALCULATION").text = row["rate"]
    return ET.tostring(root, encoding="unicode")


async def audit(db, client, user, event, details):
    await log(db, "client", client.id, event, client_id=client.id, tenant_id=client.tenant_id,
              actor=user.email, details=details)


async def review(db, client, user, source, review_key, *, snapshot=None, commit=True):
    guid = (client.tally_setup or {}).get("company_guid")
    guard(client, user, guid)
    rows = parse_chart(source)
    if any(r["rate"] for r in rows):
        from app.services.autonomous_setup import policy_for
        policy=await policy_for(db,client,guid)
        if policy:
            approved=policy.policy
            if approved.get("tax_registered") is not True or approved.get("vat_rate") is None or any(
                    r["rate"] and Decimal(r["rate"])!=Decimal(str(approved["vat_rate"])) for r in rows):
                raise HTTPException(422,"VAT ledgers must match the approved company tax policy.")
    nodes, saved = snapshot if snapshot is not None else (await live(client, guid), await local(db, client))
    payload = plan(client, guid, rows, nodes, saved)
    key = fingerprint(payload)
    if not review_key:
        return {**payload, "review_key": key}
    if key != review_key or any(r["action"] == "Conflict" for r in payload["rows"]):
        raise HTTPException(409, "The plan changed or contains conflicts. Review the CSV again.")
    job = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
        TallySetupJob.tenant_id == client.tenant_id, TallySetupJob.company_guid == guid,
        TallySetupJob.request_key == key))).scalar_one_or_none()
    if not job:
        job = TallySetupJob(client_id=client.id, tenant_id=client.tenant_id, company_guid=guid,
                            payload=payload, request_key=key, state="pending", progress={})
        db.add(job)
        await db.flush()
    elif job.state == "verified":
        job.state, job.progress = "pending", {}
    await audit(db, client, user, "ledger_import_approved", {"job_id": job.id, "plan": payload})
    if commit:
        await db.commit()
    return job_dict(job)

async def advance(db, client, user, job):
    guard(client, user, job.company_guid)
    if (job.payload["company"] != client.tally_company or job.payload["client_id"] != client.id
            or fingerprint(job.payload) != job.request_key):
        raise HTTPException(409, "Ledger approval no longer matches this company")
    if job.state == "verified":
        return job_dict(job)
    async with company_post_lock(client, client.tally_company):
        try:
            await run_step(db, client, user, job)
        except IntegrityError:
            await db.rollback()
            raise HTTPException(409, "Ledger changed concurrently. Check setup history before resuming.")
        except Exception as exc:
            job.state = "needs_attention"
            job.progress = {**job.progress, "error": str(getattr(exc, "detail", exc))[:500]}
            await audit(db, client, user, "ledger_import_paused", {"job_id": job.id, **job.progress})
        await db.commit()
        return job_dict(job)


async def run_step(db, client, user, job):
    # The client row and company advisory lock remain held for one write plus read-back.
    nodes = await live(client, job.company_guid)
    saved = await local(db, client)
    rows = job.payload["rows"]
    done = job.progress.get("count", 0)
    missing = []
    for i, row in enumerate(rows):
        action, reason = compare(row, nodes, saved)
        if action == "Conflict" or (action == "Create" and (i < done or row["action"] != "Create")):
            raise ValueError(f"{row['name']} — {reason if action == 'Conflict' else 'Previously verified ledger disappeared'}")
        if action == "Create":
            missing.append(i)
    if missing:
        index = missing[0]
        row = rows[index]
        reply = xml_root(await route_tally_xml(client, create_xml(client.tally_company, row)))
        if (reply.findtext(".//LINEERROR") or reply.findtext(".//CREATED") != "1"
                or any(int(reply.findtext(".//" + tag) or 0) for tag in ("ALTERED", "ERRORS", "EXCEPTIONS"))):
            raise ValueError(f"{row['name']} — creation not confirmed. Check Tally before resuming.")
        nodes = await live(client, job.company_guid)
        action, reason = compare(row, nodes, saved)
        if action != "Verify":
            raise ValueError(f"{row['name']} — {reason if action == 'Conflict' else 'Missing on read-back'}")
        await audit(db, client, user, "ledger_created_verified", {"job_id": job.id, "ledger": row["name"]})
        job.state = "pending"
        job.progress = {"count": index + 1, "last": row["name"]}
        return

    # Publish the client chart only after a fresh read verifies every approved row.
    for row in rows:
        record = saved.get(inventory_key(row["name"]))
        if provisional_courier(record) and row["group"] == "Indirect Expenses":
            record.group = row["group"]
            record.description = "Verified in Tally"
            await audit(db, client, user, "draft_courier_group_verified",
                        {"job_id":job.id,"ledger":row["name"],"group":row["group"]})
        if inventory_key(row["name"]) not in saved:
            db.add(Ledger(client_id=client.id, tenant_id=client.tenant_id, name=row["name"],
                          tally_name=row["name"], group=row["group"], description="Verified in Tally"))
    job.state = "verified"
    job.progress = {"count": len(rows)}
    await audit(db, client, user, "ledger_import_verified", {"job_id": job.id,
                "company_guid": job.company_guid, "verified": len(rows)})
