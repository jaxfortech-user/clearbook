"""Reviewed opening inventory for unused masters, with read-before-retry recovery.

Existing/used stock is never overwritten. Opening corrections require an
accountant's separate adjustment in Tally, not replacement of historical stock.
"""
import copy
import hashlib
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET
from sqlalchemy import select
from fastapi import HTTPException
from app.models.tally_setup_job import TallySetupJob
from app.models.document import Document
from app.services.company_setup import refresh_company, job_dict
from app.services.linked_tally import TallyGateway, company_post_lock, txt, num, quantity, active, xml_root, put
from app.core.tally_routing import route_tally_xml
from app.services.audit_service import log as audit_log

def opening_signature(node):
    rows = []
    for allocation in node.findall("BATCHALLOCATIONS.LIST"):
        raw = txt(allocation, "OPENINGBALANCE")
        if not raw: continue
        rows.append((txt(allocation, "GODOWNNAME"), txt(allocation, "BATCHNAME") or txt(allocation, "NAME") or "Primary Batch",
            str(quantity(raw)[0]), str(abs(num(txt(allocation, "OPENINGVALUE") or "0")))))
    return sorted(rows)

def expected_signature(rows):
    return sorted((row["godown"], row.get("batch") or "Primary Batch", str(Decimal(row["quantity"])), str(Decimal(row["value"]))) for row in rows)

def signature_equal(actual, expected):
    return len(actual) == len(expected) and all(a[:2] == b[:2] and Decimal(a[2]) == Decimal(b[2]) and Decimal(a[3]) == Decimal(b[3]) for a,b in zip(actual,expected))

def opening_xml(company, name, unit, rows):
    root = ET.Element("ENVELOPE")
    put(ET.SubElement(root, "HEADER"), "TALLYREQUEST", "Import Data")
    data = ET.SubElement(ET.SubElement(root, "BODY"), "IMPORTDATA")
    desc = ET.SubElement(data, "REQUESTDESC")
    put(desc, "REPORTNAME", "All Masters")
    put(ET.SubElement(desc, "STATICVARIABLES"), "SVCURRENTCOMPANY", company)
    node = ET.SubElement(ET.SubElement(ET.SubElement(data, "REQUESTDATA"), "TALLYMESSAGE"), "STOCKITEM", NAME=name, ACTION="Alter")
    total_qty = sum((Decimal(row["quantity"]) for row in rows), Decimal(0))
    total_value = sum((Decimal(row["value"]) for row in rows), Decimal(0))
    put(node, "OPENINGBALANCE", f"{total_qty} {unit}")
    put(node, "OPENINGVALUE", str(total_value))
    put(node, "OPENINGRATE", f"{total_value / total_qty} / {unit}")
    for row in rows:
        batch = ET.SubElement(node, "BATCHALLOCATIONS.LIST")
        put(batch, "GODOWNNAME", row["godown"])
        put(batch, "BATCHNAME", row.get("batch") or "Primary Batch")
        put(batch, "OPENINGBALANCE", f"{row['quantity']} {unit}")
        put(batch, "OPENINGVALUE", row["value"])
        put(batch, "OPENINGRATE", f"{Decimal(row['value']) / Decimal(row['quantity'])} / {unit}")
    return ET.tostring(root, encoding="unicode")

async def execute_opening_job(db, client, job, actor):
    from app.services.posting_controls import intent
    with intent("opening", job.id, actor, copy.deepcopy(job.payload)):
        return await _execute_approved(db, client, job, actor)


async def _execute_approved(db, client, job, actor):
    async with company_post_lock(client, client.tally_company):
        if isinstance(job, TallySetupJob):
            await db.refresh(job)
            if job.state == "verified":
                return job_dict(job)
        catalog = await refresh_company(db, client)
        if catalog["company_guid"] != job.company_guid: raise HTTPException(409, "Tally company identity changed")
        if catalog.get("books_begin") != job.payload["books_begin"].replace("-", ""):
            raise HTTPException(409, "The approved opening date differs from the Tally books beginning date")
        gateway = TallyGateway(client, client.tally_company, date(1900,1,1), date(2099,12,31))
        progress = copy.deepcopy(job.progress or {})
        grouped = defaultdict(list)
        for row in job.payload["lines"]: grouped[row["name"]].append(row)
        job.state = "running"
        await db.commit()
        try:
            history = await gateway._vouchers(date(1900,1,1), date(2099,12,31), "Date,IsCancelled,IsOptional,AllInventoryEntries.*,LedgerEntries.*")
            used = {txt(line, "STOCKITEMNAME") for voucher in history if active(voucher) for line in (voucher.findall("ALLINVENTORYENTRIES.LIST") or voucher.findall("INVENTORYENTRIES.LIST") or voucher.findall(".//INVENTORYALLOCATIONS.LIST"))}
            for name, rows in grouped.items():
                step = progress.setdefault(name, {})
                master = next((item for item in catalog["stock_items"] if item["name"] == name), None)
                if not master: raise ValueError(f"Create and verify {name} before importing its opening stock")
                if any(row["unit"] != master["unit"] for row in rows): raise ValueError(f"Opening unit differs from Tally for {name}")
                if any(row["godown"] not in catalog["godowns"] for row in rows): raise ValueError(f"Choose a verified godown for {name}")
                if master["batchwise"] and any(not row.get("batch") for row in rows): raise ValueError(f"Provide opening batch names for {name}")
                node = await gateway.object("StockItem", name, ["Name", "OpeningBalance", "OpeningValue", "BatchAllocations.*"])
                matches = signature_equal(opening_signature(node), expected_signature(rows))
                if step.get("state") in ("sending", "verified") and matches:
                    step["state"] = "verified"
                else:
                    if step.get("state") in ("sending", "verified"): raise ValueError(f"Verified opening stock for {name} changed in Tally")
                    if name in used: raise ValueError(f"{name} already has transactions. Opening inventory will not overwrite used stock")
                    raw = txt(node, "OPENINGBALANCE")
                    balance = quantity(raw)[0] if raw and raw not in ("0", "0.00") else Decimal(0)
                    if balance or num(txt(node, "OPENINGVALUE") or "0") or opening_signature(node):
                        raise ValueError(f"{name} already has opening stock. Review it in Tally before continuing")
                    step["state"] = "sending"
                    job.progress = copy.deepcopy(progress)
                    await db.commit()
                    xml_root(await route_tally_xml(client, opening_xml(client.tally_company, name, master["unit"], rows)))
                    node = await gateway.object("StockItem", name, ["Name", "OpeningBalance", "OpeningValue", "BatchAllocations.*"])
                    if not signature_equal(opening_signature(node), expected_signature(rows)):
                        raise ValueError(f"Tally has not verified the opening allocations for {name}. Check the existing master before resuming")
                    step["state"] = "verified"
                job.progress = copy.deepcopy(progress)
                await db.commit()
            progress.pop("error", None)
            job.state = "verified"
            await audit_log(db, "client", client.id, "inventory_opening_verified", tenant_id=client.tenant_id,
                client_id=client.id, actor=actor, details={"job_id": job.id, "source_document_id": job.payload["source_document_id"]})
        except Exception as exc:
            job.state = "needs_attention"
            progress["error"] = str(exc)[:700]
        job.progress = copy.deepcopy(progress)
        await db.commit()
        return job_dict(job)

async def create_opening_job(db, client, payload, actor):
    source = (await db.execute(select(Document).where(Document.id == payload["source_document_id"],
        Document.client_id == client.id, Document.tenant_id == client.tenant_id))).scalar_one_or_none()
    if not source: raise HTTPException(422, "Upload the supporting opening inventory document for this company first")
    guid = payload.pop("company_guid")
    payload["kind"] = "inventory_opening"
    key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    job = (await db.execute(select(TallySetupJob).where(TallySetupJob.client_id == client.id,
        TallySetupJob.company_guid == guid, TallySetupJob.request_key == key))).scalar_one_or_none()
    if not job:
        from app.services.posting_controls import opening_evidence
        payload["approved_by"] = actor
        payload["opening_evidence"] = await opening_evidence(db, client, [source.id])
        job = TallySetupJob(tenant_id=client.tenant_id, client_id=client.id, company_guid=guid,
            request_key=key, state="prepared", payload=payload, progress={})
        db.add(job)
        await db.flush()
        await audit_log(db, "client", client.id, "inventory_opening_approved", tenant_id=client.tenant_id,
            client_id=client.id, actor=actor, details={"job_id": job.id, "payload": payload})
        await db.commit()
    return await execute_opening_job(db, client, job, actor)
