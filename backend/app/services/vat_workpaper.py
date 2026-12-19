"""Explicit reviewed ledger mapping and immutable VAT evidence.

FTA VAT Returns User Guide: outputs boxes 1-7, inputs 9-10; 8/11/12/13/14
are totals. No tax treatment is inferred from an invoice's tax percentage.
"""
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal
from sqlalchemy import select
from types import SimpleNamespace
from app.models.client import Client
from app.models.client_period import ClientPeriod, PeriodStatus
from app.services.linked_tally import TallyGateway, txt
from app.services.tally_report_data import tally_report_vouchers, tally_control_movements


def compute_boxes(vouchers, mappings):
    by_name = {}
    seen = set()
    for row in mappings:
        key = (row["ledger_name"].strip().casefold(), row.get("voucher_id") or "")
        identity = (*key,row["box"],row["field"])
        if identity in seen:
            raise ValueError("Duplicate VAT classification for the same ledger, source and box")
        seen.add(identity)
        if row["box"] not in (0,1,2,3,4,5,6,7,9,10):
            raise ValueError("Map to an editable VAT box, or 0 for excluded entries")
        if row["box"] == 1 and not row.get("emirate"):
            raise ValueError("Confirm the reporting emirate for standard-rated supplies")
        by_name.setdefault(key,[]).append(row)
    boxes = {f"box{i}_{field}": Decimal(0) for i in (1,2,3,4,5,6,7,9,10) for field in ("amount","vat")}
    sources = []
    for v in vouchers:
        if v.declared_side == "opening_balances":
            continue
        # Settlements have no new supply/input event. VAT adjustments in journals
        # still require explicit mapping like every other financial event.
        if (v.voucher_type or "").lower() in ("receipt", "payment", "contra") and not v.tax_amount:
            # Bank charges may use Payment with VAT ledger entries.
            if v.declared_side != "bank_charges_voucher":
                continue
        entries = v.approved_entries or v.ledger_entries or []
        source = {"voucher_id": v.id, "date": str(v.voucher_date), "entries": entries,
            "verified_at": str(v.tally_verified_at)}
        for e in entries:
            name = str(e.get("ledger_name") or "").strip().casefold()
            rules = by_name.get((name,v.id)) or by_name.get((name,""))
            if not rules:
                raise ValueError(f"Classify ledger '{e.get('ledger_name')}' for VAT, including excluded party/cash entries")
            if any(r["box"] == 0 for r in rules) and len(rules)>1:
                raise ValueError("A ledger cannot be both excluded and included in the same source classification")
            for rule in rules:
                box,field=rule["box"],rule["field"]
                if not box: continue
                if box in (4,5) and field == "vat":raise ValueError("Zero-rated and exempt boxes cannot contain VAT")
                signed=Decimal(str(e.get("amount") or 0))*(1 if e.get("is_debit") else -1)
                normal=rule.get("normal_balance") or ("credit" if box<9 else "debit")
                value=signed*(-1 if normal=="credit" else 1)
                boxes[f"box{box}_{field}"]+=value
                if box==1:
                    key=f"box1_{rule['emirate']}_{field}"
                    boxes[key]=boxes.get(key,Decimal(0))+value
        sources.append(source)
    sources.sort(key=lambda row:row["voucher_id"])
    normalized_mappings=sorted(mappings,key=lambda row:(row["ledger_name"].casefold(),row.get("voucher_id") or "",row["box"],row["field"],row.get("emirate") or ""))
    fingerprint = hashlib.sha256(json.dumps({"sources": sources, "mappings": normalized_mappings},
        sort_keys=True, default=str).encode()).hexdigest()
    return boxes, fingerprint, sources


async def evidence(db, period, configuration, require_closed=False):
    if not period.is_vat_period:
        raise ValueError("This is a monthly activity workpaper, not a configured VAT return period")
    start = date.fromisoformat(configuration.get("return_start") or str(period.period_start))
    end = date.fromisoformat(configuration.get("return_end") or str(period.period_end))
    if end > period.period_end or (period.vat_quarter_end and period.vat_quarter_end != end):
        raise ValueError("The configured VAT return is incomplete; review its full return dates")
    periods = (await db.execute(select(ClientPeriod).where(ClientPeriod.client_id == period.client_id,
        ClientPeriod.tenant_id == period.tenant_id, ClientPeriod.period_start <= end,
        ClientPeriod.period_end >= start).order_by(ClientPeriod.period_start))).scalars().all()
    cursor = start
    for covered in periods:
        if require_closed and covered.status not in (PeriodStatus.CLOSED, PeriodStatus.FILED):
            continue
        if covered.period_start <= cursor <= covered.period_end:
            cursor = covered.period_end + timedelta(days=1)
    if cursor <= end:
        raise ValueError("The full VAT return period must have accounting-period coverage" + (" and CA sign-off" if require_closed else ""))
    if start.day != 1 or end < start:
        raise ValueError("Review the VAT return period dates")
    client = (await db.execute(select(Client).where(Client.id == period.client_id,
        Client.tenant_id == period.tenant_id))).scalar_one()
    from app.core.tally_routing import dashboard_tally_read
    async with dashboard_tally_read(client):
        return await _live_evidence(client, start, end, configuration)


async def _live_evidence(client, start, end, configuration):
    live = await tally_report_vouchers(client, start, end)
    # VAT is prepared from the verified live Tally company. Clearbook's local
    # voucher cache may lag behind Tally and must not silently omit transactions.
    vouchers = [SimpleNamespace(id=row["id"], declared_side=None,
        voucher_type=row["type"], tax_amount=float(row["tax_amount"]),
        approved_entries=None, ledger_entries=[{"ledger_name":entry["ledger_name"],
            "amount":float(entry["amount"]), "is_debit":entry["is_debit"]}
            for entry in row["entries"]], voucher_date=row["date"],
        narration=row["narration"], tally_verified_at="live") for row in live]
    # Voucher-specific rules may use a Clearbook ID, Tally GUID, number or
    # reference. Resolve them to the live Tally identity before calculating.
    references = {}
    for row in live:
        for reference in (row["id"], row["number"], row["reference"]):
            if reference:
                references.setdefault(str(reference).casefold(), set()).add(row["id"])
    live_mappings = []
    for mapping in configuration["mappings"]:
        rule = dict(mapping)
        source_id = rule.get("voucher_id")
        if source_id:
            matches = references.get(str(source_id).casefold(), set())
            if len(matches) != 1:
                raise ValueError("A source-specific VAT classification does not identify exactly one live Tally voucher")
            rule["voucher_id"] = next(iter(matches))
        live_mappings.append(rule)
    boxes, fingerprint, sources = compute_boxes(vouchers, live_mappings)
    gateway = TallyGateway(client, client.tally_company, start, end)
    identity = await gateway.object("Company", client.tally_company, ["Name", "GUID"])
    guid = txt(identity,"GUID")
    if not guid or guid != (client.tally_setup or {}).get("company_guid"):
        raise ValueError("Verify the selected Tally company identity first")
    configured = (client.tally_setup or {}).get("vat_control_ledgers") or []
    requested = [configuration["input_ledger"], configuration["output_ledger"]]
    if configured and set(configured) != set(requested):
        raise ValueError("VAT control ledgers differ from the company's reviewed opening setup")
    if len(set(requested)) != 2:
        raise ValueError("Select separate input and output VAT control ledgers")
    controls = {}
    movements = tally_control_movements(live, configuration["input_ledger"], configuration["output_ledger"])
    for role in ("input", "output"):
        name = configuration[f"{role}_ledger"]
        control_master = await gateway.object("Ledger",name,["Name","Parent"])
        parent = txt(control_master,"PARENT")
        seen = set()
        while parent != "Duties & Taxes":
            if not parent or parent in seen or parent == "Primary":
                raise ValueError("VAT control ledgers must belong to the company's tax control groups")
            seen.add(parent)
            parent = txt(await gateway.object("Group",parent,["Name","Parent"]),"PARENT")
        # ClosingBalance on a Tally Ledger Object is not reliably scoped by
        # SVFROMDATE/SVTODATE. Use the same date-filtered live vouchers used by
        # the workpaper and normalize debit-positive entries to each ledger's
        # normal balance (input Dr, output Cr).
        movement = movements[role]
        expected = sum((value for key,value in boxes.items() if key.endswith("_vat") and key.count("_")==1
            and (int(key.split('_')[0][3:]) >= 9) == (role == "input")), Decimal(0))
        if abs(movement-expected) > Decimal("0.01"):
            raise ValueError(f"{role.title()} VAT workpaper does not reconcile to the live control-account movement")
        controls[role] = {"ledger": name, "movement": str(movement)}
    return {"version": 1, "company_guid": guid, "from": str(start), "to": str(end),
        "configuration": configuration, "fingerprint": fingerprint, "controls": controls,
        "boxes": {key: str(value.quantize(Decimal('.01'))) for key,value in boxes.items()},
        "source_voucher_ids": [r["voucher_id"] for r in sources]}
