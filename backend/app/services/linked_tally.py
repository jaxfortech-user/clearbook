"""Tracked inventory notes followed by one financial invoice, with durable recovery.

Tally links the native batch TRACKINGNUMBER on both sides. Quantities remain
the source quantities; inventory continuity is proved with live stock reads,
not by assuming that a successful XML import prevented a second movement.
"""
import copy
import asyncio
import hashlib
import json
import re
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from app.core.database import AsyncSessionLocal, engine
from app.core.tally_routing import route_tally_xml
from app.models.voucher import Voucher
from app.models.client import Client
from app.models.tally_stock_note import TallyStockNote
from app.models.audit_log import AuditLog
from app.services.audit_service import log as audit_log
from app.services.trading_details import TradingDetails, linked_note_plan, normalize_receipt_notes, normalize_stock_items, validate_note_direction, verify_stock_readback

MAPPING_VERSION = 1
RECOVERY_COOLDOWN = timedelta(minutes=5)
TRANSPORT_TAGS = {
    "dispatch_doc_no": "BASICSHIPDOCUMENTNO", "dispatched_through": "BASICSHIPPEDBY",
    "destination": "BASICFINALDESTINATION", "carrier_name": "CARRIERNAME",
    "bill_of_lading_no": "BILLOFLADINGNO", "bill_of_lading_date": "BILLOFLADINGDATE",
    "motor_vehicle_no": "BASICSHIPVESSELNO", "consignee_name": "BASICBUYERNAME",
    "consignee_state": "CONSIGNEESTATENAME", "consignee_country": "CONSIGNEECOUNTRYNAME",
}


class LinkedPostingError(ValueError):
    pass


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def xml_root(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise LinkedPostingError(
            "Tally Connector returned an empty response from the Tally Gateway. Check that the correct "
            "Tally PC is assigned and that Tally Gateway is responding, then retry."
        )
    if "<!DOCTYPE" in raw.upper():
        raise LinkedPostingError("Unexpected XML document type from Tally")
    # Tally uses control-character enum prefixes such as &#4; Primary Batch.
    def enum_prefix(match):
        value = int(match[1][1:], 16) if match[1].lower().startswith("x") else int(match[1])
        return "" if value < 32 and value not in (9, 10, 13) else match[0]
    raw = re.sub(r"&#(x[0-9a-fA-F]+|[0-9]+);", enum_prefix, raw)
    root = ET.fromstring(raw)
    def tag(n):
        return n.tag.rsplit("}", 1)[-1].upper()
    envelope = [root] + [n for n in root if tag(n) in ("HEADER", "BODY", "RESPONSE")]
    statuses = [n for section in envelope for n in section if tag(n) == "STATUS"]
    if len(statuses) > 1 or any((n.text or "").strip() != "1" for n in statuses):
        raise LinkedPostingError("Tally reported a failed or ambiguous XML status")
    if tag(root) in ("ERROR", "ERRORMSG", "LINEERROR", "IMPORTERROR"):
        raise LinkedPostingError("Tally returned an error")
    if any(tag(n) in ("ERRORMSG", "ERROR") for n in root.iter()):
        raise LinkedPostingError("Tally returned an error")
    if any(tag(n) in ("ERRORS","EXCEPTIONS") and (n.text or "").strip() != "0"
           for n in root.iter()):
        raise LinkedPostingError("Tally reported import errors or exceptions")
    if any(tag(n) in ("LINEERROR", "IMPORTERROR") for n in root.iter()):
        detail = root.findtext(".//LINEERROR") or root.findtext(".//IMPORTERROR") or "No error detail returned"
        raise LinkedPostingError("Tally rejected the request: " + detail[:400])
    return root


def stock_group_name(parent):
    """Canonical UI name for Tally's empty/default inventory root."""
    value = (parent or "").strip()
    return "Primary" if not value or value.casefold() == "primary" else value


def txt(node, tag):
    value = node.findtext(tag)
    if value is None:
        wanted = tag.upper()
        value = next((child.text for child in node.iter()
                      if child is not node and child.tag.rsplit("}", 1)[-1].upper() == wanted and child.text), None)
    return (value or "").strip()


def put(node, tag, value):
    ET.SubElement(node, tag).text = str(value)


def num(value):
    return Decimal(str(value).replace(",", ""))


def quantity(value):
    match = re.fullmatch(r"\s*([+-]?[0-9,]+(?:\.[0-9]+)?)\s+(.+?)\s*", value or "")
    if not match:
        raise LinkedPostingError("Tally did not return a quantity with a stock unit")
    return num(match[1]), match[2].casefold()


def envelope(company, voucher):
    root = ET.Element("ENVELOPE"); header = ET.SubElement(root, "HEADER"); put(header, "TALLYREQUEST", "Import Data")
    data = ET.SubElement(ET.SubElement(root, "BODY"), "IMPORTDATA")
    desc = ET.SubElement(data, "REQUESTDESC"); put(desc, "REPORTNAME", "Vouchers")
    put(ET.SubElement(desc, "STATICVARIABLES"), "SVCURRENTCOMPANY", company)
    ET.SubElement(ET.SubElement(data, "REQUESTDATA"), "TALLYMESSAGE").append(voucher)
    return ET.tostring(root, encoding="unicode")


def details_for(v):
    purchase = v.voucher_type.lower() == "purchase"
    details = TradingDetails.model_validate(dict(invoice_subtype=v.invoice_subtype,
        stock_items=normalize_stock_items(v.stock_items, v.voucher_type),
        delivery_notes=[] if purchase else v.delivery_notes or [],
        receipt_notes=normalize_receipt_notes(v.receipt_notes or (v.delivery_notes if purchase else [])),
        logistics_mode=v.logistics_mode, party_address=v.party_address))
    validate_note_direction(details, v.voucher_type)
    if v.voucher_type.lower() not in ("sales", "purchase") or details.logistics_mode != "linked_notes":
        raise LinkedPostingError("Linked notes require a Sales or Purchase item invoice")
    if any(n.date > v.voucher_date for n in details.delivery_notes + details.receipt_notes):
        raise LinkedPostingError("Notes dated after the invoice are not supported by the notes-first workflow")
    return details


def transport_xml(node, note):
    for key, tag in TRANSPORT_TAGS.items():
        if note.get(key):
            value = str(note[key]).replace("-", "") if key == "bill_of_lading_date" else note[key]
            put(node, tag, value)
    if note.get("consignee_name"):
        put(node, "CONSIGNEEMAILINGNAME", note["consignee_name"])
    if note.get("consignee_address"):
        address = ET.SubElement(node, "BASICBUYERADDRESS.LIST", TYPE="String")
        for line in note["consignee_address"].splitlines(): put(address, "BASICBUYERADDRESS", line)


def batch_xml(parent, item, tracking, purchase):
    batch = ET.SubElement(parent, "BATCHALLOCATIONS.LIST")
    for tag, value in (("GODOWNNAME", item["godown"]), ("BATCHNAME", item.get("batch") or "Primary Batch"), ("TRACKINGNUMBER", tracking)):
        put(batch, tag, value)
    put(batch, "AMOUNT", f"{(-1 if purchase else 1)*num(item['amount']):.2f}")
    for tag in ("ACTUALQTY", "BILLEDQTY"): put(batch, tag, f"{num(item['quantity']):.6f} {item['per']}")


def note_xml(v, company, note):
    purchase = note["voucher_type"] == "Receipt Note"
    node = ET.Element("VOUCHER", VCHTYPE=note["voucher_type"], ACTION="Create", OBJVIEW="Invoice Voucher View", REMOTEID=note["remote_id"])
    for tag, value in (("GUID", note["remote_id"]), ("DATE", note["details"]["date"].replace("-", "")),
                       ("VOUCHERTYPENAME", note["voucher_type"]), ("PERSISTEDVIEW", "Invoice Voucher View"),
                       ("ISINVOICE", "Yes"), ("VOUCHERNUMBER", note["number"]), ("REFERENCE", note["number"]),
                       ("PARTYLEDGERNAME", v.party_name), ("NARRATION", f"{note['voucher_type']} {note['number']} linked to Clearbook invoice {v.id}" + (" | " + note['details']['notes'] if note['details'].get('notes') else ""))):
        put(node, tag, value)
    transport_xml(node, note["details"])
    for item in note["items"]:
        line = ET.SubElement(node, "ALLINVENTORYENTRIES.LIST")
        for tag, value in (("STOCKITEMNAME", item["name"]), ("ISDEEMEDPOSITIVE", "Yes" if purchase else "No"),
                           ("RATE", f"{num(item['unit_price']):.6f}/{item['per']}"),
                           ("AMOUNT", f"{(-1 if purchase else 1)*num(item['amount']):.2f}"),
                           ("ACTUALQTY", f"{num(item['quantity']):.6f} {item['per']}"),
                           ("BILLEDQTY", f"{num(item['quantity']):.6f} {item['per']}")):
            put(line, tag, value)
        batch_xml(line, item, note["tracking_number"], purchase)
    return envelope(company, node)


def invoice_entries(v):
    entries = copy.deepcopy(v.approved_entries or v.ledger_entries or [])
    if not entries or any(not isinstance(e, dict) for e in entries):
        raise LinkedPostingError("The approved invoice ledger entries are missing")
    for entry in entries:
        if entry["ledger_name"].casefold() == v.party_name.casefold() and not entry.get("bill_ref"):
            entry["bill_ref"] = v.bill_ref
    return entries


def invoice_xml(v, company, details, plan):
    from app.api.v1.tally import _build_voucher_xml
    root = ET.fromstring(_build_voucher_xml(company, v.voucher_type, v.voucher_date, v.narration or "",
        # Stock moves once, on the notes. A warehouse printed on the invoice must not add
        # a second untracked allocation beside the tracked ones below.
        invoice_entries(v), stock_items=[{**item.model_dump(mode="json"), "godown": "", "batch": ""}
                                         for item in details.stock_items],
        invoice_subtype="item_invoice", reference=v.bill_ref or ""))
    node = root.find(".//VOUCHER"); node.set("REMOTEID", v.id); put(node, "GUID", v.id)
    put(node, "REFERENCEDATE", v.voucher_date.strftime("%Y%m%d"))
    if v.party_address:
        address = ET.SubElement(node, "ADDRESS.LIST", TYPE="String")
        for line in v.party_address.splitlines(): put(address, "ADDRESS", line)
    for note in plan:
        ref = ET.SubElement(node, "INVOICEDELNOTES.LIST")
        put(ref, "BASICSHIPDELIVERYNOTE", note["number"])
        put(ref, "BASICSHIPPINGDATE", note["details"]["date"].replace("-", ""))
    lines = node.findall("ALLINVENTORYENTRIES.LIST")
    if len(lines) != len(details.stock_items): raise LinkedPostingError("Invoice stock lines do not match the reviewed allocations")
    for i, line in enumerate(lines):
        for note in plan:
            for item in note["items"]:
                if item["stock_line_index"] == i:
                    batch_xml(line, item, note["tracking_number"], v.voucher_type.lower() == "purchase")
    return ET.tostring(root, encoding="unicode")


def identity(node):
    return node.get("REMOTEID") or txt(node, "REMOTEID") or txt(node, "GUID")


def active(node):
    return all(txt(node, key).strip().casefold() not in {"yes","true","1"}
               for key in ("ISCANCELLED", "ISOPTIONAL", "ISDELETED"))


def tracking_signature(node):
    rows = Counter()
    for line in node.findall("ALLINVENTORYENTRIES.LIST"):
        for batch in line.findall("BATCHALLOCATIONS.LIST"):
            actual, unit = quantity(txt(batch, "ACTUALQTY")); billed, billed_unit = quantity(txt(batch, "BILLEDQTY"))
            rows[(txt(line, "STOCKITEMNAME").casefold(), txt(line, "RATE"),
                  txt(batch, "GODOWNNAME"), txt(batch, "BATCHNAME"), txt(batch, "TRACKINGNUMBER"),
                  actual, unit, billed, billed_unit, num(txt(batch, "AMOUNT")))] += 1
    return rows


def normalized_tracking(node):
    rows = defaultdict(lambda: [Decimal(0), Decimal(0), Decimal(0)])
    for key, count in tracking_signature(node).items():
        name, rate, godown, batch, tracking, actual, actual_unit, billed, billed_unit, amount = key
        rate_number, rate_unit = rate.split("/", 1)
        group = (name, num(rate_number), rate_unit.casefold(), godown, batch, tracking, actual_unit, billed_unit)
        rows[group][0] += actual*count; rows[group][1] += billed*count; rows[group][2] += amount*count
    return dict(rows)


def verify_node(actual, expected, *, financial=False, stock_items=None):
    checks = {"remote_id": identity(actual) == identity(expected), "active": active(actual)}
    for tag in ("DATE", "VOUCHERTYPENAME", "PARTYLEDGERNAME", "REFERENCE", "NARRATION"):
        checks[tag.lower()] = txt(actual, tag) == txt(expected, tag)
    checks["tracking_godowns_batches_quantities_values"] = normalized_tracking(actual) == normalized_tracking(expected)
    # Top-level and batch quantities both matter: an untracked extra line is never ignored.
    def quantities(node):
        totals = defaultdict(lambda: [Decimal(0), Decimal(0), Decimal(0)])
        for line in node.findall("ALLINVENTORYENTRIES.LIST"):
            actual, actual_unit = quantity(txt(line, "ACTUALQTY")); billed, billed_unit = quantity(txt(line, "BILLEDQTY"))
            key = (txt(line, "STOCKITEMNAME").casefold(), txt(line, "ISDEEMEDPOSITIVE").lower(), actual_unit, billed_unit)
            totals[key][0] += actual; totals[key][1] += billed; totals[key][2] += num(txt(line, "AMOUNT"))
        return dict(totals)
    checks["inventory_lines"] = quantities(actual) == quantities(expected)
    if financial:
        checks["invoice_reference_date"] = txt(actual, "REFERENCEDATE") == txt(expected, "REFERENCEDATE")
        checks["item_mode"] = txt(actual, "ISINVOICE").lower() == "yes"
        checks["stock_rates_units_cost_centres"] = verify_stock_readback(actual, stock_items)
        def summarize_rows(rows):
            totals = defaultdict(Decimal)
            bills = Counter()
            for row in rows:
                name, amount = txt(row, "LEDGERNAME").casefold(), txt(row, "AMOUNT")
                bill_rows = [(txt(bill, "NAME"), txt(bill, "BILLTYPE"), txt(bill, "AMOUNT"))
                             for bill in row.findall("BILLALLOCATIONS.LIST")]
                if not name and not amount and not any(any(bill) for bill in bill_rows):
                    continue
                if not name or not amount:
                    raise LinkedPostingError("Tally returned an incomplete financial ledger entry")
                totals[name] += num(amount)
                for ref, kind, value in bill_rows:
                    if not any((ref, kind, value)):
                        continue  # empty native subcollection placeholder
                    if not value:
                        raise LinkedPostingError("Tally returned a bill allocation without an amount")
                    bills[(ref, kind, num(value))] += 1
            return dict(totals), bills

        def ledgers(node):
            # Native exports expose both the original ledger rows and an
            # ALLLEDGERENTRIES projection including inventory accounting rows.
            # Compare one representation, not their combined duplicate values.
            direct = node.findall("LEDGERENTRIES.LIST")
            projection = node.findall("ALLLEDGERENTRIES.LIST")
            populated = lambda row: bool(txt(row, "LEDGERNAME") or txt(row, "AMOUNT"))
            if any(populated(row) for row in direct):
                rows = direct + node.findall("ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST")
            else:
                rows = list(projection)
                direct_names = {txt(row, "LEDGERNAME").casefold() for row in rows if populated(row)}
                rows += [row for row in node.findall("ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST")
                         if txt(row, "LEDGERNAME").casefold() not in direct_names]
            result = summarize_rows(rows)
            if any(populated(row) for row in direct) and any(populated(row) for row in projection):
                if summarize_rows(projection) != result:
                    raise LinkedPostingError("Tally financial ledger export views disagree; review the existing invoice")
            return result
        checks["signed_ledger_amounts_and_bill_allocations"] = ledgers(actual) == ledgers(expected)
        checks["invoice_note_references"] = Counter((txt(n, "BASICSHIPDELIVERYNOTE"), txt(n, "BASICSHIPPINGDATE")) for n in actual.findall("INVOICEDELNOTES.LIST")) == Counter((txt(n, "BASICSHIPDELIVERYNOTE"), txt(n, "BASICSHIPPINGDATE")) for n in expected.findall("INVOICEDELNOTES.LIST"))
        if expected.find("ADDRESS.LIST") is not None:
            checks["party_address"] = [x.text or "" for x in actual.findall("ADDRESS.LIST/ADDRESS")] == [x.text or "" for x in expected.findall("ADDRESS.LIST/ADDRESS")]
    else:
        # Native receipt-note exports include empty ledger collection placeholders.
        # They are not financial entries; any populated ledger, amount (even zero)
        # or bill allocation must still fail the inventory-only check.
        rows = actual.findall("LEDGERENTRIES.LIST") + actual.findall("ALLLEDGERENTRIES.LIST")
        checks["no_financial_ledger_rows"] = not any(
            txt(row, "LEDGERNAME") or txt(row, "AMOUNT") or any(
                txt(bill, "NAME") or txt(bill, "AMOUNT") or txt(bill, "BILLTYPE")
                for bill in row.findall("BILLALLOCATIONS.LIST")) for row in rows)
        for tag in TRANSPORT_TAGS.values():
            if txt(expected, tag): checks[tag.lower()] = txt(actual, tag) == txt(expected, tag)
        if expected.find("BASICBUYERADDRESS.LIST") is not None:
            checks["consignee_address"] = [x.text or "" for x in actual.findall("BASICBUYERADDRESS.LIST/BASICBUYERADDRESS")] == [x.text or "" for x in expected.findall("BASICBUYERADDRESS.LIST/BASICBUYERADDRESS")]
    return {"verified": all(checks.values()), "checks": checks, "tally_master_id": txt(actual, "MASTERID"), "tally_voucher_number": txt(actual, "VOUCHERNUMBER")}


HISTORY = ("*,AllInventoryEntries.*,InventoryEntriesIn.*,InventoryEntriesOut.*,AllInventoryEntries.BatchAllocations.*,"
           "AllInventoryEntries.AccountingAllocations.*,AllLedgerEntries.*,LedgerEntries.*")


class TallyGateway:
    def __init__(self, client, company, first, last):
        self.client, self.company, self.first, self.last = client, company, first, last

    async def object(self, kind, name, fields):
        xml = f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Object</TYPE><SUBTYPE>{kind}</SUBTYPE><ID TYPE="Name">{escape(name)}</ID></HEADER><BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{escape(self.company)}</SVCURRENTCOMPANY><SVFROMDATE>{self.first:%Y%m%d}</SVFROMDATE><SVTODATE>{self.last:%Y%m%d}</SVTODATE><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><FETCHLIST>' + ''.join(f'<FETCH>{f}</FETCH>' for f in fields) + '</FETCHLIST></DESC></BODY></ENVELOPE>'
        root = xml_root(await route_tally_xml(self.client, xml))
        matches = [n for n in root.iter(kind.upper()) if (n.get("NAME") or txt(n, "NAME")).strip() == name]
        if len(matches) > 1:
            raise LinkedPostingError("Tally returned ambiguous object identities")
        result = matches[0] if matches else None
        if result is None: raise LinkedPostingError(f"Tally did not return the requested {kind}: {name}")
        return result

    async def collection(self, name, entity, fields, *, dated=False):
        """Read a bounded master collection from the explicitly selected company."""
        fetch = "<FETCH>" + escape(",".join(fields)) + "</FETCH>"
        period = (f'<SVFROMDATE>{self.first:%Y%m%d}</SVFROMDATE><SVTODATE>{self.last:%Y%m%d}</SVTODATE>') if dated else ''
        xml = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>'
               f'<TYPE>Collection</TYPE><ID>CB{escape(name)}</ID></HEADER><BODY><DESC>'
               f'<STATICVARIABLES><SVCURRENTCOMPANY>{escape(self.company)}</SVCURRENTCOMPANY>'
               f'{period}'
               f'<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE>'
               f'<COLLECTION NAME="CB{escape(name)}"><TYPE>{escape(entity)}</TYPE>{fetch}</COLLECTION>'
               f'</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>')
        root = xml_root(await route_tally_xml(self.client, xml))
        collection = next((node for node in root.iter()
                           if node.tag.rsplit("}", 1)[-1].upper() == "COLLECTION"), None)
        if collection is None:
            raise LinkedPostingError(f"Tally did not return the {name} master list; no names were assumed")
        nodes = list(collection)
        if not nodes:
            entity_name = entity.upper()
            nodes = [node for node in root.iter()
                     if node.tag.rsplit("}", 1)[-1].upper() == entity_name]
        return nodes

    async def inventory_masters(self, stock_names=()):
        """Fetch the live company inventory catalog; never create or infer masters."""
        from app.services.autonomous_policy import POLICY_COMPANY_FIELDS, tax_identity_key
        company = await self.object("Company", self.company, POLICY_COMPANY_FIELDS + ["StartingFrom", "BooksFrom"])
        guid = txt(company, "GUID")
        if not guid:
            raise LinkedPostingError("Tally company identity could not be verified")
        bound_guid = (getattr(self.client, "tally_setup", None) or {}).get("company_guid")
        if bound_guid and bound_guid != guid:
            raise LinkedPostingError("The connected company GUID differs from the verified setup. Reconnect and review this company before posting")
        # Fail fast on a busy PC. Do not queue additional exports behind a timeout.
        godown_nodes = await self.collection("Godowns", "Godown", ["Name", "Parent"])
        item_nodes = await self.collection("StockItems", "StockItem",
                                           ["Name", "BaseUnits", "IsBatchwiseOn", "Parent"])
        master_warnings = []
        failed_sections = []
        try:
            group_nodes = await self.collection("StockGroups", "StockGroup", ["Name", "Parent"])
        except LinkedPostingError as exc:
            master_warnings.append("Tally stock groups could not be read: " + str(exc))
            failed_sections.append("stock_groups")
            group_nodes = []
        try:
            unit_nodes = await self.collection("Units", "Unit", ["Name", "FormalName", "IsSimpleUnit", "DecimalPlaces"])
        except LinkedPostingError as exc:
            master_warnings.append("Tally units could not be read: " + str(exc))
            failed_sections.append("units")
            unit_nodes = []
        godowns = sorted({txt(n, "NAME") or n.get("NAME", "") for n in godown_nodes if txt(n, "NAME") or n.get("NAME")})
        stock_groups = sorted({txt(n, "NAME") or n.get("NAME", "") for n in group_nodes if txt(n, "NAME") or n.get("NAME")}, key=str.casefold)
        # Primary is Tally's reserved root, not a stored StockGroup object.
        # Offer it explicitly after a successful company-scoped group export.
        # Never select it for the user, and never offer it on a failed export.
        if "stock_groups" not in failed_sections and not any(
                name.casefold() == "primary" for name in stock_groups):
            stock_groups.append("Primary")
            stock_groups.sort(key=str.casefold)
        units = sorted({txt(n, "NAME") or n.get("NAME", "") for n in unit_nodes if txt(n, "NAME") or n.get("NAME")}, key=str.casefold)
        unit_precision = {}
        for node in unit_nodes:
            name = txt(node, "NAME") or node.get("NAME", "")
            raw = txt(node, "DECIMALPLACES")
            if name and raw.isdigit(): unit_precision[name] = int(raw)
        stock_items = []
        for node in item_nodes:
            name = txt(node, "NAME") or node.get("NAME", "")
            if name:
                stock_items.append({"name": name, "unit": txt(node, "BASEUNITS"),
                                    "batchwise": txt(node, "ISBATCHWISEON").lower() == "yes",
                                    "parent": stock_group_name(txt(node, "PARENT"))})
        stock_items.sort(key=lambda row: row["name"].casefold())
        # Batches are transaction allocations, not globally unique masters. Fetch the
        # batches actually used by each invoice item, scoped to this company/item.
        batches = await self.batch_masters(stock_names) if stock_names else {}
        from app.services.autonomous_policy import discover_facts
        trace = {}
        facts = await discover_facts(self, company, self.client, trace)
        return {"company_guid": guid, "company": self.company, "policy_facts": facts, "policy_trace":trace,
                "policy_tax_identity": tax_identity_key(getattr(self.client, "trn", None)),
                "tracking_enabled": txt(company, "ISTRACKINGON").lower() == "yes",
                "books_begin": txt(company, "BOOKSFROM"),
                "financial_year_start": txt(company, "STARTINGFROM"),
                "godowns": godowns, "stock_items": stock_items, "stock_groups": stock_groups,
                "units": units, "unit_precision": unit_precision, "master_warnings": master_warnings, "failed_sections": failed_sections, "batches": batches,
                "synced_at": utcnow().isoformat()}

    async def batch_masters(self, stock_names, *, openings_only=False):
        names = set(stock_names)
        result = {name: set() for name in names}
        requested_names = {inventory_key(name): name for name in names}
        if names:
            try:
                # StockItem Object exports with batch allocations can stall
                # native Tally. One company-scoped collection covers openings.
                nodes = await self.collection('ItemOpeningBatches', 'StockItem', ['Name', 'BatchAllocations.BatchName'])
                for node in nodes:
                    name = txt(node, 'NAME') or node.get('NAME', '')
                    target_name = requested_names.get(inventory_key(name))
                    if not target_name:
                        continue
                    for batch in node.findall('.//BATCHALLOCATIONS.LIST'):
                        value = txt(batch, 'BATCHNAME') or txt(batch, 'NAME')
                        if value:
                            result[target_name].add(value)
            except LinkedPostingError:
                pass
        if names and not openings_only:
            # Batch names also originate in receipt transactions, not just openings.
            vouchers = await self.history()
            for voucher in vouchers:
                if not active(voucher) or txt(voucher, "DATE") > f"{self.last:%Y%m%d}": continue
                lines = voucher.findall("ALLINVENTORYENTRIES.LIST") or voucher.findall("INVENTORYENTRIES.LIST") or voucher.findall(".//INVENTORYALLOCATIONS.LIST")
                for line in lines:
                    name = txt(line, "STOCKITEMNAME")
                    target_name = requested_names.get(inventory_key(name))
                    if not target_name: continue
                    for batch in line.findall("BATCHALLOCATIONS.LIST"):
                        value = txt(batch, "BATCHNAME")
                        if value: result[target_name].add(value)
        return {name: sorted(values, key=str.casefold) for name, values in result.items()}

    async def readiness(self, plan, catalog=None, availability=False, *, stock_snapshot=None):
        catalog = catalog or await self.inventory_masters({i["name"] for n in plan for i in n["items"]})
        issues = []
        def issue(code, message, note=None, item=None):
            issues.append({"code": code, "message": message, "note": note, "item": item})
        if not catalog["tracking_enabled"]:
            issue("tracking_disabled", "Enable delivery/receipt tracking in this Tally company")
        for warning in catalog.get("master_warnings", []):
            issue("catalog_incomplete", warning)
        masters = {inventory_key(row["name"]): row for row in catalog["stock_items"]}
        godowns = {inventory_key(name) for name in catalog["godowns"]}
        for note in plan:
            for item in note["items"]:
                name = item["name"]
                master = masters.get(inventory_key(name))
                if inventory_key(item.get("godown")) not in godowns:
                    issue("godown_missing", f"Choose a verified Tally godown for {name}", note["number"], name)
                if not master:
                    issue("item_missing", f"Match or create {name} in company Tally Setup", note["number"], name)
                    continue
                if inventory_key(master.get("unit")) != inventory_key(item["per"]):
                    issue("unit_mismatch", f"{name}: invoice unit {item['per']}, Tally unit {master.get('unit')}", note["number"], name)
                precision = catalog.get("unit_precision", {}).get(master.get("unit"))
                if precision is not None and item.get("quantity") is not None and num(item["quantity"]).quantize(Decimal(1).scaleb(-precision)) != num(item["quantity"]):
                    issue("unit_precision", f"{name}: quantity exceeds the {precision} decimal places supported by its Tally unit", note["number"], name)
                if master["batchwise"]:
                    item_batches = next((batches for item_name, batches in catalog.get("batches", {}).items()
                                         if inventory_key(item_name) == inventory_key(name)), [])
                    known = {inventory_key(batch) for batch in item_batches}
                    # A new batch first exists in Tally when its purchase posts. While a
                    # sale is only being prepared, count it as zero stock so the sale waits
                    # for that purchase. Posting passes no snapshot and stays strict.
                    unknown = inventory_key(item.get("batch")) not in known
                    if not item.get("batch") or (note["voucher_type"] != "Receipt Note" and unknown and stock_snapshot is None):
                        issue("batch_review", f"Choose a verified batch for {name}", note["number"], name)
        if availability and not issues and any(n["voucher_type"] == "Delivery Note" for n in plan):
            try:
                issues.extend(await self.availability_issues(plan, stock_snapshot=stock_snapshot)
                              if stock_snapshot is not None else await self.availability_issues(plan))
            except Exception as exc:
                issue("stock_unverified", f"Stock availability could not be verified: {exc}")
        return {"ready": not issues, "issues": issues, "company_guid": catalog["company_guid"],
                "reason": "; ".join(row["message"] for row in issues)}

    async def preflight(self, plan, catalog=None):
        result = await self.readiness(plan, catalog)
        if not result["ready"]:
            raise LinkedPostingError(result["reason"])
        return result["company_guid"]

    async def availability_issues(self, plan, *, stock_snapshot=None):
        """Reconstruct dated stock by item/location/batch, never use today's stock for backdated sales."""
        wanted = {(i["name"], i["godown"], i.get("batch") or "Primary Batch")
                  for n in plan for i in n["items"]}
        wanted_names = {key[0] for key in wanted}
        balances = defaultdict(Decimal)
        masters = await self.stock_collection('OpeningStock', ['Name', 'BaseUnits', 'OpeningBalance',
            'BatchAllocations.GodownName', 'BatchAllocations.BatchName',
            'BatchAllocations.OpeningBalance', 'BatchAllocations.OpeningValue'])
        for name in sorted(wanted_names):
            master = masters.get(name)
            if master is None or master.find('OPENINGBALANCE') is None:
                raise LinkedPostingError(f'Opening stock for {name} was not returned by Tally; availability is unverified')
            opening = txt(master, "OPENINGBALANCE")
            total = quantity(opening)[0] if opening and opening.strip() not in ("0", "0.00") else Decimal(0)
            allocated = Decimal(0)
            for batch in master.findall(".//BATCHALLOCATIONS.LIST"):
                raw = txt(batch, "OPENINGBALANCE")
                if not raw: continue
                qty = quantity(raw)[0]
                allocated += qty
                key = (name, txt(batch, "GODOWNNAME"), txt(batch, "BATCHNAME") or txt(batch, "NAME") or "Primary Batch")
                balances[key] += qty
            if total != allocated:
                raise LinkedPostingError(f"Opening stock allocations for {name} could not be reconciled by godown and batch")
        last = max(date.fromisoformat(n["details"]["date"]) for n in plan)
        vouchers = await self.history()
        # Up to the same day as the closing balance it is reconciled with. Later movements never count for an earlier note.
        until = f"{max(last, self.last):%Y%m%d}"
        exported_movements = []
        for voucher in vouchers:
            if not active(voucher) or txt(voucher, "DATE") > until: continue
            lines = voucher.findall("ALLINVENTORYENTRIES.LIST") or voucher.findall("INVENTORYENTRIES.LIST") or (voucher.findall('INVENTORYENTRIESIN.LIST')+voucher.findall('INVENTORYENTRIESOUT.LIST')) or voucher.findall(".//INVENTORYALLOCATIONS.LIST")
            for line in lines:
                name = txt(line, "STOCKITEMNAME")
                if name not in wanted_names:
                    continue
                batches = line.findall('BATCHALLOCATIONS.LIST')
                line_qty = txt(line, 'ACTUALQTY')
                line_physical = abs(quantity(line_qty)[0]) if line_qty else None
                if not batches and line_qty and quantity(line_qty)[0] != 0:
                    raise LinkedPostingError(f'Tally omitted batch allocations for a physical movement of {name}; availability is unverified')
                allocated_physical = Decimal(0)
                for batch in batches:
                    raw = txt(batch, "ACTUALQTY")
                    if not raw:
                        if line_physical:
                            raise LinkedPostingError(f'Tally omitted a batch movement quantity for {name}; availability is unverified')
                        continue
                    physical_qty = quantity(raw)[0]
                    allocated_physical += abs(physical_qty)
                    if physical_qty == 0:
                        continue
                    direction = txt(line, 'ISDEEMEDPOSITIVE').casefold()
                    if direction not in ('yes', 'no'):
                        raise LinkedPostingError(f'Tally omitted the movement direction for {name}; availability is unverified')
                    qty = abs(physical_qty) * (1 if direction == "yes" else -1)
                    tracking = txt(batch, 'TRACKINGNUMBER').strip()
                    if tracking.casefold() in ('not applicable', 'primary', ''):
                        tracking = ''
                    exported_movements.append((txt(voucher, "DATE"),
                        (name, txt(batch, "GODOWNNAME"), txt(batch, "BATCHNAME") or "Primary Batch"),
                        qty, txt(voucher, 'VOUCHERTYPENAME').strip().casefold(), tracking))
                if line_physical is not None and line_physical != allocated_physical:
                    raise LinkedPostingError(f'Physical movement allocations for {name} do not reconcile to the inventory line quantity; availability is unverified')
        # Native Tally read-back projects the linked note's actual quantity on
        # the financial invoice too, even though that invoice moves no stock.
        # Match the explicit tracking reference and allocation, never just the
        # item/amount/date, before excluding that second representation.
        note_quantities = defaultdict(Decimal)
        note_tracking = set()
        for _, key, qty, kind, tracking in exported_movements:
            if tracking and kind in ('receipt note', 'delivery note'):
                note_quantities[(kind, tracking, key)] += qty
                note_tracking.add((kind, tracking))
        invoiced_quantities = defaultdict(Decimal)
        movements = []
        for day, key, qty, kind, tracking in exported_movements:
            note_kind = {'purchase': 'receipt note', 'sales': 'delivery note'}.get(kind)
            if tracking and (note_kind, tracking) in note_tracking:
                linked_key = (note_kind, tracking, key)
                physical = note_quantities.get(linked_key)
                if physical is None or physical * qty <= 0:
                    raise LinkedPostingError(f'Linked invoice stock allocation for {key[0]} differs from its tracked note; availability is unverified')
                invoiced_quantities[linked_key] += abs(qty)
                if invoiced_quantities[linked_key] > abs(physical):
                    raise LinkedPostingError(f'Linked invoice quantities for {key[0]} exceed its tracked note; availability is unverified')
                continue
            movements.append((day, key, qty))
        # A partial detail export must never make unavailable stock appear safe.
        closing = await self.stock([i for n in plan for i in n["items"]])
        for name in closing:
            opening_total = sum((value for key, value in balances.items() if key[0] == name), Decimal(0))
            movement_total = sum((qty for _, key, qty in movements if key[0] == name), Decimal(0))
            reconstructed = opening_total + movement_total
            if reconstructed != num(closing[name]):
                raise LinkedPostingError(f"Detailed stock history for {name} does not reconcile to Tally closing stock: opening {opening_total} + movements {movement_total} = {reconstructed}, Tally closing {closing[name]}; availability is unverified")
        movements.sort(key=lambda row: row[0])
        issued = defaultdict(Decimal)
        cursor = 0
        issues = []
        for note in sorted(plan, key=lambda n: (n["details"]["date"], n["number"])):
            day = note["details"]["date"].replace("-", "")
            while cursor < len(movements) and movements[cursor][0] <= day:
                _, key, qty = movements[cursor]
                balances[key] += qty
                cursor += 1
            for item in note["items"]:
                key = (item["name"], item["godown"], item.get("batch") or "Primary Batch")
                required = num(item["quantity"])
                if note["voucher_type"] == "Delivery Note":
                    if stock_snapshot is not None:
                        # Exclude simulated deliveries from the live balance so
                        # several proposals can be checked against it together.
                        stock_snapshot.append(dict(day=day, key=[*key, item["per"]],
                            available=str(balances[key] + issued[key]), quantity=str(required)))
                    issued[key] += required
                    if balances[key] < required:
                        issues.append({"code": "insufficient_stock", "note": note["number"], "item": item["name"],
                            "message": f"{note['number']}: {item['name']} needs {required} {item['per']} at {item['godown']}; verified available {balances[key]}. Import reviewed opening inventory or earlier purchase receipts first"})
                    balances[key] -= required
                else:
                    balances[key] += required
        return issues

    async def history(self):
        """Every voucher with its stock and ledger lines. One wording for all callers, so one posting asks for it once."""
        return await self._vouchers(date(1900,1,1), date(2099,12,31), HISTORY)

    async def find_sent(self, remote_id, day, **find_args):
        """Read back an entry that was just sent, on its own date. Anything unexpected falls back to the full search."""
        rows = [n for n in await self._vouchers(day, day, HISTORY) if identity(n) == remote_id]
        return rows[0] if len(rows) == 1 else await self.find(remote_id, **find_args)

    async def _vouchers(self, first, last, fetch):
        xml = f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>CBLinkedVouchers</ID></HEADER><BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{escape(self.company)}</SVCURRENTCOMPANY><SVFROMDATE>{first:%Y%m%d}</SVFROMDATE><SVTODATE>{last:%Y%m%d}</SVTODATE><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME="CBLinkedVouchers"><TYPE>Voucher</TYPE><FETCH>{fetch}</FETCH><FILTER>CBLinkedDates</FILTER></COLLECTION><SYSTEM TYPE="Formulae" NAME="CBLinkedDates">$Date &gt;= ##SVFromDate AND $Date &lt;= ##SVToDate</SYSTEM></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>'
        root = xml_root(await route_tally_xml(self.client, xml))
        collection = root.find(".//COLLECTION")
        if collection is None:
            raise LinkedPostingError("Tally export did not return a voucher collection; absence cannot be established safely")
        # CMPINFO also contains <VOUCHER>count</VOUCHER>. Only collection
        # objects are transactions; summary counters must never enter checks.
        return list(collection.iter("VOUCHER"))

    async def find(self, remote_id, source_number=None, voucher_type=None, party_name=None):
        # Search identity headers across company history, not just expected dates: a
        # manually moved voucher must never look absent and trigger another Create.
        vouchers = await self.history()
            # Tally's reduced native-method export substitutes the native GUID
            # in the REMOTEID attribute, even when RemoteID is requested. The
            # complete voucher export preserves the imported Clearbook REMOTEID.
            # Use the same export shape for identity discovery and verification.
        if source_number:
            conflicts = [n for n in vouchers if active(n) and identity(n) != remote_id
                and txt(n, "VOUCHERTYPENAME").casefold() == voucher_type.casefold()
                and source_number.casefold() in (txt(n,"REFERENCE").casefold(),txt(n,"VOUCHERNUMBER").casefold())
                and (not party_name or txt(n,"PARTYLEDGERNAME").casefold() == party_name.casefold())]
            if conflicts:
                raise LinkedPostingError("An active Tally record already uses this source number with a different identity. Review it instead of creating another movement")
        matches = [n for n in vouchers if identity(n) == remote_id]
        if len(matches) > 1: raise LinkedPostingError("Duplicate Tally remote identities require manual review; no further writes were sent")
        if not matches: return None
        actual_date = datetime.strptime(txt(matches[0], "DATE"), "%Y%m%d").date()
        full = await self._vouchers(actual_date, actual_date, HISTORY)
        matches = [n for n in full if identity(n) == remote_id]
        if len(matches) != 1:
            raise LinkedPostingError("Tally identity changed during export; no absence or matching record can be established safely")
        return matches[0]

    async def stock_collection(self, name, fields, *, dated=False):
        """Read stock through native collections; individual Object exports can freeze Tally."""
        nodes = await self.collection(name, 'StockItem', fields, dated=dated)
        result = {}
        for node in nodes:
            item_name = txt(node, 'NAME') or node.get('NAME', '')
            if not item_name:
                continue
            if item_name in result:
                raise LinkedPostingError(f'Tally returned duplicate stock masters for {item_name}')
            result[item_name] = node
        return result

    async def stock(self, items):
        snapshot = {}
        requested = {(i['name'], i['per']) for i in items}
        if not requested:
            return snapshot
        masters = await self.stock_collection('ClosingStock', ['Name', 'BaseUnits', 'ClosingBalance'], dated=True)
        for name, unit in sorted(requested):
            node = masters.get(name)
            if node is None:
                raise LinkedPostingError(f'Tally did not return closing stock for {name}')
            value = txt(node, "CLOSINGBALANCE")
            # Tally sometimes exports an explicit zero without its unit.
            if node.find("CLOSINGBALANCE") is not None and value.replace(" ", "") in ("", "0", "0.00", "0.000000"):
                qty, actual_unit = Decimal(0), txt(node, "BASEUNITS").casefold()
            else: qty, actual_unit = quantity(value)
            if actual_unit != unit.casefold(): raise LinkedPostingError(f"Stock unit mismatch for {name}")
            snapshot[name] = str(qty)
        return snapshot

    async def write(self, xml):
        root = xml_root(await route_tally_xml(self.client, xml))
        if num(root.findtext(".//CREATED") or "0") != 1 or num(root.findtext(".//ERRORS") or "0") != 0:
            raise LinkedPostingError("Tally did not confirm exactly one created voucher; recovery must read its identity before another write")


class InsufficientStock(LinkedPostingError):
    pass


async def verify_direct_stock(client, voucher, details, catalog):
    """Prove stock for a sale without a delivery note.

    With several locations or batches, every line needs an exact warehouse and
    batch, proved from dated Tally movements. Rechecked under the posting
    company lock before a new write.
    """
    if voucher.voucher_type != 'Sales' or not details.stock_items:
        return
    masters = {row['name']: row for row in catalog['stock_items']}
    if len(catalog.get('godowns') or []) != 1 or any(masters.get(row.name, {}).get('batchwise') for row in details.stock_items):
        if any(row.godown not in catalog.get('godowns', []) or row.name not in masters
               or (masters[row.name].get('batchwise') and not row.batch) for row in details.stock_items):
            raise LinkedPostingError('Review warehouse or batch allocations before posting this stock invoice.')
        gateway = TallyGateway(client, client.tally_company, voucher.voucher_date, voucher.voucher_date)
        issues = await gateway.availability_issues([dict(number=voucher.bill_ref or str(voucher.id),
            voucher_type='Delivery Note', details=dict(date=voucher.voucher_date.isoformat()),
            items=[row.model_dump(mode='json') for row in details.stock_items])])
        if issues:
            raise InsufficientStock('; '.join(row['message'] for row in issues))
        return
    gateway = TallyGateway(client, client.tally_company, voucher.voucher_date, voucher.voucher_date)
    needed = {}
    rows = [row.model_dump(mode='json') for row in details.stock_items]
    for row in rows:
        needed[row['name']] = needed.get(row['name'], Decimal(0)) + num(row['quantity'])
    balances = await gateway.stock(rows)
    for name, quantity in needed.items():
        if num(balances[name]) < quantity:
            raise InsufficientStock(f'Insufficient verified stock for {name}. Post the matching purchase first or review the quantity.')


def inventory_key(value):
    return " ".join(str(value or "").split()).casefold()


def _inventory_signature(value, kind):
    text = inventory_key(value)
    dimensions = tuple(sorted(re.findall(r"(?<![a-z0-9])(\d+(?:\.\d+)?)\s*(mm|cm|m|inch|inches|in)\b", text)))
    text = re.sub(r"(?<![a-z0-9])(\d+(?:\.\d+)?)\s*(mm|cm|m|inch|inches|in)\b", r"\1\2", text)
    tokens = re.findall(r"[a-z0-9]+", text)
    if kind == "godowns":
        tokens = ["site" if token in {"warehouse", "godown", "location", "store", "depot"} else token for token in tokens]
    return dimensions, frozenset(tokens)


def _unique_inventory_match(source, choices, kind):
    """Return only an exact/strong, unique candidate; never choose a default."""
    if kind == "stock_items":
        from app.services.line_classification import same_stock_code, stock_identity
        codes, _ = stock_identity({"name": source})
        if codes:
            coded = [c for c in choices if codes == stock_identity({"name": c})[0]]
            if coded:
                return coded[0] if len(coded) == 1 and same_stock_code({"name": source}, {"name": coded[0]}) else None
            choices = [c for c in choices if not stock_identity({"name": c})[0]]
    # A slash can separate an SKU from its description ("BV15 / Valve"),
    # but it is also part of common dimensions such as "1/2 inch". Only
    # split a stock name on a slash when it is spaced like a delimiter; keep
    # fractions together so an otherwise exact Tally description can match.
    phrases = [part.strip() for part in re.split(r"\s+/\s+|[|\n;]+", str(source or "")) if part.strip()] if kind == "stock_items" else [str(source or "").strip()]
    source_signatures = [_inventory_signature(part, kind) for part in phrases]
    ranked = []
    for choice in choices:
        best = 0.0
        for dims, tokens in source_signatures:
            target_dims, target_tokens = _inventory_signature(choice, kind)
            if not tokens or dims != target_dims:
                continue
            if tokens == target_tokens:
                best = 1.0
                break
            overlap = len(tokens & target_tokens)
            score = 2 * overlap / (len(tokens) + len(target_tokens)) if tokens and target_tokens else 0
            best = max(best, score)
        threshold = 1.0 if kind == "batches" else (0.88 if kind == "stock_items" else 0.80)
        if best >= threshold:
            ranked.append((best, choice))
    ranked.sort(key=lambda row: (-row[0], row[1].casefold()))
    if not ranked:
        return None
    if len(ranked) > 1 and (ranked[0][0] == ranked[1][0] or ranked[0][0] - ranked[1][0] < 0.12):
        return None
    return ranked[0][1]


def _quantity_fits(quantity, precision):
    from decimal import InvalidOperation
    try:
        value = Decimal(str(quantity))
        return value.is_finite() and value > 0 and (
            precision is None or value.normalize().as_tuple().exponent >= -int(precision))
    except (InvalidOperation, TypeError, ValueError):
        return False


def resolve_inventory_mappings(details, catalog, mappings, *, default_missing_godown=False):
    """Apply confirmed aliases and learn conservative unique company catalog matches."""
    mappings = copy.deepcopy(mappings or {})
    godowns = {inventory_key(name): name for name in catalog.get("godowns", [])}
    items = {inventory_key(row["name"]): row for row in catalog.get("stock_items", [])}
    item_aliases = mappings.get("stock_items", {})
    unit_aliases = mappings.get("units", {})
    godown_aliases = mappings.get("godowns", {})
    # Only draft preparation may infer a location. Never save a blank alias
    # or infer a different location during approval, retries or posting.
    sole = None
    if default_missing_godown and len(catalog.get("godowns", [])) == 1:
        candidate = catalog["godowns"][0]
        locations = [row.godown for row in details.stock_items]
        locations.extend(a.godown for note in details.delivery_notes + details.receipt_notes
                         for a in note.allocations)
        if inventory_key(candidate) and all(
            inventory_key(godown_aliases.get(inventory_key(value), value)) == inventory_key(candidate)
            for value in locations if inventory_key(value)
        ):
            sole = candidate
    batch_aliases = mappings.get("batches", {})
    learned = {"stock_items": {}, "godowns": {}, "batches": {}, "units": {}}
    source_names = [row.name for row in details.stock_items]
    resolved_items = []
    for row in details.stock_items:
        source_name = row.name
        source_unit = row.per
        source_key = inventory_key(source_name)
        target = item_aliases.get(source_key)
        if isinstance(target, dict):
            tally_name, tally_unit = target.get("name"), target.get("unit")
        else:
            match = items.get(inventory_key(target or source_name))
            if not target and not match:
                # Invoice extraction often prefixes a SKU before a slash while
                # Tally stores the same human-readable item description. Learn
                # only a unique strong name match whose base unit is compatible.
                compatible = [master["name"] for master in catalog.get("stock_items", [])
                              if _unit_equivalent(source_unit, master.get("unit", ""))
                              and _quantity_fits(row.quantity, catalog.get("unit_precision", {}).get(master.get("unit")))]
                candidate = _unique_inventory_match(source_name, compatible, "stock_items")
                if candidate:
                    from app.services.line_classification import stock_identity
                    codes, _ = stock_identity({"name": source_name})
                    if codes and sum(stock_identity(master)[0] == codes for master in catalog["stock_items"]) > 1:
                        candidate = None
                match = items.get(inventory_key(candidate)) if candidate else None
                if match:
                    target = {"name": match["name"], "unit": match["unit"]}
                    item_aliases[source_key] = target
                    learned["stock_items"][source_key] = target
            tally_name, tally_unit = (match or {}).get("name"), (match or {}).get("unit")
        changes = {}
        if tally_name:
            changes["name"] = tally_name
        mapped_unit = unit_aliases.get(inventory_key(source_unit))
        if isinstance(target, dict) and target.get("unit"):
            mapped_unit = target["unit"]
        if mapped_unit:
            changes["per"] = mapped_unit
        elif tally_unit and inventory_key(tally_unit) == inventory_key(source_unit):
            changes["per"] = tally_unit
        elif tally_unit and _unit_equivalent(source_unit, tally_unit):
            changes["per"] = tally_unit
            unit_aliases[inventory_key(source_unit)] = tally_unit
            learned["units"][inventory_key(source_unit)] = tally_unit
        resolved_items.append(row.model_copy(update=changes))
    details.stock_items = resolved_items
    for note in details.delivery_notes + details.receipt_notes:
        for allocation in note.allocations:
            source_item_name = source_names[allocation.stock_line_index]
            tally_item_name = details.stock_items[allocation.stock_line_index].name
            raw_godown = allocation.godown
            key = inventory_key(raw_godown)
            target_godown = (godown_aliases.get(key) or godowns.get(key)) if key else sole
            if key and target_godown:
                godown_aliases[key] = target_godown
                learned["godowns"][key] = target_godown
            if target_godown:
                allocation.godown = target_godown
            raw_batch_key = f"{inventory_key(source_item_name)}::{inventory_key(allocation.batch)}"
            canonical_batch_key = f"{inventory_key(tally_item_name)}::{inventory_key(allocation.batch)}"
            source_batch = allocation.batch
            target_batch = batch_aliases.get(raw_batch_key) or batch_aliases.get(canonical_batch_key)
            if target_batch:
                allocation.batch = target_batch
            else:
                item_batches = catalog.get("batches", {}).get(tally_item_name, [])
                canonical_batch = next((batch for batch in item_batches if inventory_key(batch) == inventory_key(allocation.batch)), None)
                if canonical_batch:
                    allocation.batch = canonical_batch
                    if inventory_key(canonical_batch) != inventory_key(source_batch):
                        batch_aliases[canonical_batch_key] = canonical_batch
                        learned["batches"][canonical_batch_key] = canonical_batch
    for note in details.delivery_notes + details.receipt_notes:
        for allocation in note.allocations:
            master = items.get(inventory_key(details.stock_items[allocation.stock_line_index].name))
            if master and not master.get("batchwise"):
                allocation.batch = ""
    mappings["stock_items"] = item_aliases
    mappings["godowns"] = godown_aliases
    mappings["units"] = unit_aliases
    mappings["batches"] = batch_aliases
    learned = {kind: values for kind, values in learned.items() if values}
    return details, mappings, learned


def _unit_equivalent(source, target):
    from app.services.line_classification import canonical_unit
    return canonical_unit(source).casefold() == canonical_unit(target).casefold()


def apply_inventory_mappings(details, catalog, mappings):
    """Compatibility wrapper; applies shared conservative resolver to all callers."""
    return resolve_inventory_mappings(details, catalog, mappings)[0]



@asynccontextmanager
async def company_post_lock(client, company):
    scope = f"clearbook-tally:{getattr(client, 'tenant_id', '')}:{company.strip().casefold()}"
    async with engine.connect() as connection:
        locked = (await connection.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:scope, 0))"), {"scope": scope})).scalar_one()
        if not locked: raise LinkedPostingError("Another Clearbook posting is running for this Tally company. Wait and retry")
        try: yield
        finally:
            await connection.execute(text("SELECT pg_advisory_unlock(hashtextextended(:scope, 0))"), {"scope": scope})


class PostingStore:
    def __init__(self, v, company, attempt_id):
        self.v, self.company, self.attempt_id = v, company, attempt_id

    async def load(self):
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(Voucher).where(Voucher.id == self.v.id, Voucher.tenant_id == self.v.tenant_id))).scalar_one()
            if row.tally_post_attempt_id != self.attempt_id or row.status != "posting_to_tally":
                raise LinkedPostingError("Posting ownership changed; this worker must stop")
            return copy.deepcopy(row.tally_linked_posting or {})

    async def never_sent(self, step_id, sent_at):
        """Proof for stops saved by earlier releases: this exact attempt failed on Jaxfor's own lock, which comes before sending."""
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(AuditLog.details).where(AuditLog.entity_id == self.v.id,
                AuditLog.tenant_id == self.v.tenant_id, AuditLog.action == "linked_recovery_required")
                .order_by(AuditLog.created_at))).scalars().all()
        steps = [d.get("step") or {} for d in rows if (d or {}).get("step_id") == step_id]
        first = next((s for s in steps if s.get("sent_at") == sent_at), {})
        return "LockNotAvailableError" in str(first.get("last_error") or "")

    async def heartbeat(self):
        async with AsyncSessionLocal() as db:
            result = await db.execute(update(Voucher).where(Voucher.id == self.v.id,
                Voucher.tally_post_attempt_id == self.attempt_id, Voucher.status == "posting_to_tally")
                .values(tally_post_started_at=utcnow()))
            if result.rowcount != 1: raise LinkedPostingError("Posting ownership changed")
            await db.commit()

    async def save_inventory_mappings(self, company_guid, company_mappings, learned):
        if not learned:
            return
        async with AsyncSessionLocal() as db:
            client = (await db.execute(select(Client).where(Client.id == self.v.client_id,
                Client.tenant_id == self.v.tenant_id).with_for_update())).scalar_one_or_none()
            if not client or client.tally_company != self.company:
                raise LinkedPostingError("The saved Tally company changed; inventory mappings were not saved")
            all_maps = copy.deepcopy(client.tally_inventory_mappings or {})
            all_maps[company_guid] = copy.deepcopy(company_mappings)
            client.tally_inventory_mappings = all_maps
            client.updated_at = utcnow()
            await audit_log(db, "client", client.id, "tally_inventory_mappings_learned",
                client_id=client.id, tenant_id=client.tenant_id,
                details={"company_guid": company_guid, "matches": learned})
            await db.commit()

    async def save(self, state, event, step_id=None):
        try:
            await self._save(state, event, step_id)
        except IntegrityError:
            raise LinkedPostingError("A delivery/receipt note number is already reserved by another invoice for this client")

    async def _save(self, state, event, step_id=None):
        async with AsyncSessionLocal() as db:
            claimed = await db.execute(update(Voucher).where(Voucher.id == self.v.id, Voucher.tenant_id == self.v.tenant_id,
                Voucher.tally_post_attempt_id == self.attempt_id, Voucher.status == "posting_to_tally")
                .values(tally_linked_posting=copy.deepcopy(state), tally_post_started_at=utcnow(), updated_at=utcnow()))
            if claimed.rowcount != 1:
                await db.rollback(); raise LinkedPostingError("Posting ownership changed; no further Tally writes are permitted")
            if event == "linked_plan_prepared":
                for note in state["notes"]:
                    db.add(TallyStockNote(tenant_id=self.v.tenant_id, client_id=self.v.client_id, voucher_id=self.v.id,
                        company=self.company, note_type=note["voucher_type"], number_key=note["number"].casefold(),
                        remote_id=note["remote_id"], note_date=date.fromisoformat(note["details"]["date"]), state="prepared"))
            if step_id and step_id != self.v.id:
                await db.execute(update(TallyStockNote).where(TallyStockNote.remote_id == step_id,
                    TallyStockNote.voucher_id == self.v.id).values(state=state["steps"][step_id]["state"], updated_at=utcnow()))
            await audit_log(db, "voucher", self.v.id, event, client_id=self.v.client_id, tenant_id=self.v.tenant_id,
                details={"company": self.company, "attempt_id": self.attempt_id, "step_id": step_id,
                         "step": state["steps"].get(step_id) if step_id else None})
            await db.commit()


def stock_after(before, note, purchase):
    expected = {k: num(v) for k, v in before.items()}
    if note:
        for item in note["items"]:
            expected[item["name"]] += (1 if purchase else -1)*num(item["quantity"])
    return {k: str(v) for k,v in expected.items()}


async def read_back(gateway, remote_id, day, **find_args):
    if hasattr(gateway, "find_sent"):
        return await gateway.find_sent(remote_id, date.fromisoformat(day), **find_args)
    return await gateway.find(remote_id, **find_args)


async def run_workflow(v, company, gateway, store, now=utcnow):
    """A gateway/store seam lets failure and crash recovery be tested without Tally."""
    details = details_for(v)
    catalog = None
    if hasattr(gateway, "inventory_masters"):
        catalog = await gateway.inventory_masters({i.name for i in details.stock_items})
        company_mappings = (getattr(gateway.client, "tally_inventory_mappings", None) or {}).get(catalog["company_guid"], {})
        details, company_mappings, learned = resolve_inventory_mappings(details, catalog, company_mappings)
        catalog["batches"].update(await gateway.batch_masters({row.name for row in details.stock_items}))
        details, company_mappings, learned_again = resolve_inventory_mappings(details, catalog, company_mappings)
        for kind, values in learned_again.items(): learned.setdefault(kind, {}).update(values)
        catalog["batches"].update(await gateway.batch_masters({row.name for row in details.stock_items}))
    plan = linked_note_plan(v.id, details)
    plan.sort(key=lambda n:(n["details"]["date"], n["number"]))
    company_guid = await gateway.preflight(plan, catalog) if catalog is not None else await gateway.preflight(plan)
    if catalog is not None and hasattr(store, "save_inventory_mappings"):
        await store.save_inventory_mappings(company_guid, company_mappings, learned)
    expected_invoice = invoice_xml(v, company, details, plan)
    payload_hash = hashlib.sha256(json.dumps({"mapping": MAPPING_VERSION, "company": company, "guid": company_guid,
        "notes": plan, "invoice_xml": expected_invoice}, sort_keys=True).encode()).hexdigest()
    state = await store.load()
    recovering = bool(state)
    if state and state.get("payload_hash") != payload_hash:
        raise LinkedPostingError("Approved data, mapping or Tally company identity changed. Reconcile the existing linked records before continuing")
    if not state:
        if hasattr(gateway, "readiness"):
            readiness = await gateway.readiness(plan, catalog, availability=True)
            if not readiness["ready"]: raise LinkedPostingError(readiness["reason"])
        state = {"mapping_version": MAPPING_VERSION, "company": company, "company_guid": company_guid,
                 "payload_hash": payload_hash, "notes": plan, "steps": {}, "verified": False}
        for note in plan:
            state["steps"][note["remote_id"]] = {"kind": note["voucher_type"], "number": note["number"], "date": note["details"]["date"], "state": "prepared"}
        state["steps"][v.id] = {"kind": v.voucher_type, "number": v.bill_ref or "", "date": v.voucher_date.isoformat(), "state": "prepared"}
        await store.save(state, "linked_plan_prepared")
    else:
        state["verified"] = False
        await store.save(state, "linked_recovery_started")
    all_items = [i for n in plan for i in n["items"]]
    phases = [(n["remote_id"], note_xml(v, company, n), n) for n in plan] + [(v.id, expected_invoice, None)]
    invoice_result = None
    for remote_id, xml, note in phases:
        step = state["steps"][remote_id]; expected = ET.fromstring(xml).find(".//VOUCHER")
        try:
            find_args = {"source_number": note["number"] if note else v.bill_ref,
                         "voucher_type": note["voucher_type"] if note else v.voucher_type,
                         "party_name": None if note else v.party_name}
            actual = await gateway.find(remote_id, **find_args)
            if actual is None:
                if step["state"] == "verified":
                    raise LinkedPostingError("A previously verified Tally record is missing; it will not be recreated automatically")
                if step.get("sent_at") and hasattr(store, "never_sent") and await store.never_sent(remote_id, step["sent_at"]):
                    step.pop("sent_at")
                sent_at = datetime.fromisoformat(step["sent_at"]) if step.get("sent_at") else None
                if sent_at and now()-sent_at < RECOVERY_COOLDOWN:
                    raise LinkedPostingError("The previous write may still be finishing. Wait five minutes before recovery; do not create another voucher")
                if sent_at:
                    raise LinkedPostingError("A prior linked write remains uncertain. Reconcile its identity before continuing.")
                if recovering and note and note["voucher_type"] == "Delivery Note" and hasattr(gateway, "readiness"):
                    readiness = await gateway.readiness([note], catalog, availability=True)
                    if not readiness["ready"]: raise LinkedPostingError(readiness["reason"])
                before = await gateway.stock(all_items)
                step.update(state="sending", stock_before=before, sent_at=now().isoformat(), last_error=None)
                await store.save(state, "linked_write_started", remote_id)
                await gateway.write(xml)
                actual = await read_back(gateway, remote_id, step["date"], **find_args)
                if actual is None: raise LinkedPostingError("Tally has not returned the submitted remote identity; reconcile before retrying")
            elif step["state"] == "prepared":
                raise LinkedPostingError("An unexpected Tally record already uses this remote identity; reconcile it before adopting it")
            verification = verify_node(actual, expected, financial=note is None,
                stock_items=[item.model_dump(mode="json") for item in details.stock_items])
            if not verification["verified"]:
                step["verification"] = verification
                raise LinkedPostingError("Tally read-back differs from the approved linked record; no later records were posted")
            if not step.get("stock_verified"):
                after = await gateway.stock(all_items)
                wanted = stock_after(step["stock_before"], note, v.voucher_type.lower()=="purchase")
                if {k:num(x) for k,x in after.items()} != {k:num(x) for k,x in wanted.items()}:
                    step["stock_after"] = after; step["stock_expected"] = wanted
                    raise LinkedPostingError("Stock continuity failed or another user changed stock. Review the recorded movement; no automatic duplicate write was sent")
                step["stock_after"] = after
                step["stock_verified"] = True
            step.update(state="verified", verification=verification, verified_at=now().isoformat(), last_error=None)
            await store.save(state, "linked_record_verified", remote_id)
            if note is None: invoice_result = verification
        except Exception as exc:
            # Preserve 'sending' uncertainty. Persisted verified steps remain immutable evidence.
            step["last_error"] = str(exc)[:500]
            # It failed before leaving Jaxfor, so there is nothing in Tally to reconcile.
            unsent = step["state"] == "sending" and getattr(exc, "write_not_sent", False)
            if unsent: step.pop("sent_at", None)
            if step["state"] != "verified": step["state"] = "verification_required" if step.get("sent_at") else "prepared"
            await store.save(state, "linked_write_not_sent" if unsent else "linked_recovery_required", remote_id)
            raise
    # Linking the invoice must not erase or change the original per-delivery details.
    for note in plan:
        rid = note["remote_id"]
        actual = await read_back(gateway, rid, note["details"]["date"], source_number=note["number"], voucher_type=note["voucher_type"])
        expected = ET.fromstring(note_xml(v, company, note)).find(".//VOUCHER")
        result = verify_node(actual, expected) if actual is not None else {"verified": False}
        if not result["verified"]:
            state["steps"][rid].update(state="verification_required", verification=result,
                last_error="Final read-back of a linked note failed after invoice posting")
            await store.save(state, "linked_recovery_required", rid)
            raise LinkedPostingError("Final linked-note verification failed; review the existing records before retrying")
    state["verified"] = True
    state["verified_at"] = now().isoformat()
    await store.save(state, "linked_workflow_verified")
    return {"success": True, "verified": True, "tally_voucher_id": invoice_result["tally_master_id"] or invoice_result["tally_voucher_number"],
            "verification": {"verified": True, "checks": {"all_native_notes_verified": True, "invoice_tracking_verified": True,
                "stock_moved_once": True}, "notes": [{"remote_id": n["remote_id"], **state["steps"][n["remote_id"]]} for n in plan],
                "invoice": state["steps"][v.id]}, "linked_posting": state}


async def post_linked(v, company, client, attempt_id):
    if not attempt_id:
        return {"success": False, "error": "A persisted posting claim is required before sending linked stock notes"}
    store = PostingStore(v, company, attempt_id)
    try:
        details = details_for(v)
        first = min(n.date for n in details.delivery_notes + details.receipt_notes)
        if client.period_locked_until and first <= client.period_locked_until:
            raise LinkedPostingError("A delivery/receipt date falls in a locked period")
        gateway = TallyGateway(client, company, first, v.voucher_date)
        async def keepalive():
            while True:
                await asyncio.sleep(30)
                await store.heartbeat()
        lease = asyncio.create_task(keepalive())
        try:
            return await run_workflow(v, company, gateway, store)
        finally:
            lease.cancel()
            try: await lease
            except asyncio.CancelledError: pass
    except Exception as exc:
        # Once a plan is reserved, all errors go through read-before-retry recovery.
        try: state = await store.load()
        except Exception:
            return {"success": False, "ambiguous": True, "error": "Posting ownership changed or recovery state is unavailable. Refresh before retrying"}
        if not state and isinstance(exc, ConnectionError):
            return {"success": False, "offline": True, "error": str(exc)}
        from app.services.posting_controls import PostingBusy
        return {"success": False, "ambiguous": bool(state), "busy": isinstance(exc, PostingBusy), "error": str(exc),
                "linked_posting": state}


async def verify_cancellation(v, client):
    state = v.tally_linked_posting or {}
    first = min(date.fromisoformat(n["details"]["date"]) for n in state["notes"])
    gateway = TallyGateway(client, state["company"], first, v.voucher_date)
    if await gateway.preflight(state["notes"]) != state["company_guid"]:
        raise LinkedPostingError("The Tally company identity changed")
    for remote_id, step in state["steps"].items():
        node = await gateway.find(remote_id)
        if node is None and step["state"] != "verified":
            sent_at = datetime.fromisoformat(step["sent_at"]) if step.get("sent_at") else None
            if not sent_at or utcnow()-sent_at >= RECOVERY_COOLDOWN: continue
        if node is None or txt(node, "ISCANCELLED").lower() != "yes":
            raise LinkedPostingError("Cancel the invoice and every created linked note in Tally first; records may not be silently discarded")
    return True


def inventory_reviews(stock_items, notes, catalog, mappings):
    """Server is the single authority for matches and uncertain suggestions."""
    masters = {inventory_key(row["name"]): row for row in catalog["stock_items"]}
    result = []
    for raw in stock_items:
        source = raw if isinstance(raw, dict) else raw.model_dump()
        name, unit = source["name"], source.get("per") or source.get("unit") or ""
        alias = mappings.get("stock_items", {}).get(inventory_key(name))
        target = alias.get("name") if isinstance(alias, dict) else alias
        master = masters.get(inventory_key(target or name))
        mapped_unit = alias.get("unit") if isinstance(alias, dict) else mappings.get("units", {}).get(inventory_key(unit))
        unit_ok = bool(master and _unit_equivalent(mapped_unit or unit, master["unit"]))
        result.append({"source_name": name, "source_unit": unit, "tally_name": master["name"] if master else "",
            "matched": unit_ok, "unit_ok": unit_ok, "saved": bool(alias),
            "suggestion": None if unit_ok else _unique_inventory_match(name,
                [row["name"] for row in masters.values() if _unit_equivalent(unit, row["unit"])], "stock_items")})
    locations = {}
    for note in notes or []:
        value = note if isinstance(note, dict) else note.model_dump()
        for allocation in value.get("allocations", []):
            source = allocation.get("godown", "")
            mapped = mappings.get("godowns", {}).get(inventory_key(source), source)
            locations[source] = {"tally_name": mapped if mapped in catalog["godowns"] else "",
                "suggestion": _unique_inventory_match(source, catalog["godowns"], "godowns")}
    return {"items": result, "godowns": locations}
