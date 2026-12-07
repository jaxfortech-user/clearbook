from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import httpx
import re
import xml.etree.ElementTree as ET
from datetime import date
from typing import Optional

from app.core.database import get_db
from app.core.tally_routing import route_tally_xml
from app.core.deps import get_current_user
from app.models.client import Client
from app.models.ledger import Ledger
from app.models.tenant import Tenant
from app.models.tally_connector import TallyConnector
from app.core.tally_tunnel import tunnel_manager

from app.core.tally_access import tally_access

router = APIRouter(dependencies=[Depends(tally_access)])

# Standard ledgers seeded into Clearbook's DB when a Tally company is first configured.
# These are also pushed to TallyPrime by the /tally-masters/push-standard endpoint.
_STANDARD_LEDGER_SEEDS = [
    ("Output VAT 5%",                  "Output VAT 5%",                  "Duties & Taxes"),
    ("Input VAT 5%",                   "Input VAT 5%",                   "Duties & Taxes"),
    ("VAT Payable",                    "VAT Payable",                    "Duties & Taxes"),
    ("Sales Account",                  "Sales Account",                  "Sales Accounts"),
    ("Purchase Account",               "Purchase Account",               "Purchase Accounts"),
    ("Sales Return",                   "Sales Return",                   "Sales Accounts"),
    ("Purchase Return",                "Purchase Return",                "Purchase Accounts"),
    ("Service Charges",                "Service Charges",                "Indirect Expenses"),
    ("Courier Charges",                "Courier Charges",                "Direct Expenses"),
    ("Freight & Forwarding Charges",   "Freight & Forwarding Charges",   "Direct Expenses"),
    ("Discount Allowed",               "Discount Allowed",               "Indirect Expenses"),
    ("Discount Received",              "Discount Received",              "Indirect Incomes"),
    ("Other Income",                   "Other Income",                   "Indirect Incomes"),
    ("Other Expenses",                 "Other Expenses",                 "Indirect Expenses"),
    ("Bank Charges",                   "Bank Charges",                   "Indirect Expenses"),
    ("Bank Interest Received",         "Bank Interest Received",         "Indirect Incomes"),
    ("Cash",                           "Cash",                           "Cash-in-Hand"),
    ("Bank Account",                   "Bank Account",                   "Bank Accounts"),
]


async def _seed_standard_ledgers(tenant_id: str, db: AsyncSession) -> int:
    """Insert standard ledgers for a tenant if they don't already exist. Returns count added."""
    existing_result = await db.execute(
        select(Ledger.tally_name).where(Ledger.tenant_id == tenant_id)
    )
    existing = {row[0] for row in existing_result.all()}
    added = 0
    import uuid as _uuid
    from datetime import datetime as _dt
    for name, tally_name, group in _STANDARD_LEDGER_SEEDS:
        if tally_name not in existing:
            db.add(Ledger(
                id=str(_uuid.uuid4()),
                tenant_id=tenant_id,
                name=name,
                tally_name=tally_name,
                group=group,
                is_active=True,
                created_at=_dt.utcnow(),
                updated_at=_dt.utcnow(),
            ))
            added += 1
    if added:
        await db.commit()
    return added


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class TallyConfig(BaseModel):
    host: str = "localhost"
    port: int = 9000


class TallySettingsUpdate(BaseModel):
    tally_host: Optional[str] = None
    tally_port: Optional[int] = None
    tally_company: Optional[str] = None
    connector_id: Optional[str] = None  # "" unassigns


# ── DB-backed settings endpoints (Gap 3 fix) ─────────────────────────────────

@router.get("/settings/{client_id}")
async def get_tally_settings(client_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    connector = None
    if client.connector_id:
        c_result = await db.execute(select(TallyConnector).where(TallyConnector.id == client.connector_id))
        connector = c_result.scalar_one_or_none()
    return {
        "client_id": client.id,
        "tally_host": client.tally_host or "localhost",
        "tally_port": client.tally_port or 9000,
        "tally_company": client.tally_company or "",
        "tally_connector_status": client.tally_connector_status or "not_installed",
        "connector_id": client.connector_id,
        "connector_name": connector.name if connector else None,
    }


@router.patch("/settings/{client_id}")
async def update_tally_settings(
    client_id: str,
    payload: TallySettingsUpdate,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    had_company = bool(client.tally_company)
    old_connection = (client.tally_company, client.connector_id, client.tally_host, client.tally_port)
    if payload.tally_host is not None:
        client.tally_host = payload.tally_host
    if payload.tally_port is not None:
        client.tally_port = payload.tally_port
    if payload.tally_company is not None:
        client.tally_company = payload.tally_company
    if payload.connector_id is not None:
        if payload.connector_id == "":
            client.connector_id = None
            client.tally_connector_status = "not_installed"
        else:
            c_result = await db.execute(
                select(TallyConnector).where(
                    TallyConnector.id == payload.connector_id,
                    TallyConnector.tenant_id == client.tenant_id,
                )
            )
            connector = c_result.scalar_one_or_none()
            if not connector:
                raise HTTPException(status_code=404, detail="Connector not found for this tenant")
            client.connector_id = connector.id
            client.tally_connector_status = (
                connector.status if tunnel_manager.is_connected(connector.id) else "offline"
            )

    if old_connection != (client.tally_company, client.connector_id, client.tally_host, client.tally_port):
        client.tally_setup = {}
        client.tally_last_sync = None
    await db.commit()
    await db.refresh(client)

    # Auto-seed standard ledgers into Clearbook the first time a Tally company is configured.
    ledgers_seeded = 0
    if not had_company and client.tally_company:
        ledgers_seeded = await _seed_standard_ledgers(client.tenant_id, db)

    return {"success": True, "client_id": client.id, "ledgers_seeded": ledgers_seeded}


@router.get("/test/{client_id}")
async def test_tally_connection(client_id: str, db: AsyncSession = Depends(get_db)):
    """Test Tally connection via tunnel (production) or direct HTTP (dev)."""
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    from app.services.company_setup import refresh_company
    try:
        catalog = await refresh_company(db, client)
        return {"connected": True, "message": f"Verified Tally company: {catalog['company']}",
                "company_guid": catalog["company_guid"], "setup": client.tally_setup}
    except Exception as exc:
        await db.rollback()
        raise HTTPException(503, str(exc))


# ── Legacy direct test (dev only) ────────────────────────────────────────────

@router.post("/test-connection")
def test_tally_connection_direct(config: TallyConfig):
    from app.core.config import settings
    if not settings.DEBUG:
        raise HTTPException(403, "Use the saved client connector in production")

    xml = """<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>
<BODY><EXPORTDATA><REQUESTDESC><REPORTNAME>List of Companies</REPORTNAME>
</REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>"""
    try:
        response = _post_tally_xml(config.host, config.port, xml)
        return {"connected": True, "message": "Connected to Tally successfully.", "bytes": len(response)}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Tally unreachable: {str(e)}")


@router.post("/companies")
def list_tally_companies(config: TallyConfig):
    from app.core.config import settings
    if not settings.DEBUG:
        raise HTTPException(403, "Use the saved client connector in production")

    xml = """<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>
<BODY><EXPORTDATA><REQUESTDESC><REPORTNAME>List of Companies</REPORTNAME>
<STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
</STATICVARIABLES></REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>"""
    try:
        response = _post_tally_xml(config.host, config.port, xml)
        root = ET.fromstring(response)
        companies = [c.text for c in root.iter("BASICCOMPANYNAME") if c.text]
        return {"companies": companies}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Tally unreachable: {str(e)}")


# ── Voucher import ────────────────────────────────────────────────────────────

class VoucherEntry(BaseModel):
    ledger_name: str
    is_debit: bool
    amount: float


class VoucherRequest(BaseModel):
    client_id: str
    company: str
    voucher_type: str
    date: date
    narration: str
    entries: list[VoucherEntry]
    auto_create_ledgers: bool = False


@router.post("/voucher")
async def post_voucher(payload: VoucherRequest, db: AsyncSession = Depends(get_db)):
    raise HTTPException(410, "Use the saved voucher approval and posting workflow")


# ── XML helpers (unchanged from your original) ───────────────────────────────

def _post_tally_xml(host: str, port: int, xml_body: str) -> str:
    with httpx.Client(timeout=10.0) as client:
        response = client.post(
            f"http://{host}:{port}",
            content=xml_body.encode("utf-8"),
            headers={"Content-Type": "application/xml"},
        )
        response.raise_for_status()
        return response.text


def _build_voucher_xml(company, voucher_type, date, narration, entries,
                       stock_items=None, invoice_subtype=None, reference="", master_id="", dispatch=None) -> str:
    """
    Build Tally Import XML for a voucher.
    - stock_items present + invoice_subtype == 'item_invoice' → Item Invoice view with inventory lines
    - Otherwise → standard Accounting Voucher view
    """
    tally_date = date.strftime("%Y%m%d")
    narration, dispatch_tags = _apply_dispatch(narration, dispatch)
    vch_type_map = {
        "payment": "Payment", "receipt": "Receipt", "journal": "Journal",
        "contra": "Contra", "sales": "Sales", "purchase": "Purchase",
        "credit note": "Credit Note", "debit note": "Debit Note",
    }
    tally_vch_type = vch_type_map.get((voucher_type or "journal").lower(), "Journal")
    bill_types = {"payment", "receipt", "sales", "purchase", "credit note", "debit note"}
    use_bill = tally_vch_type.lower() in bill_types
    # Payments/receipts settle open bills; invoices open a New Ref;
    # credit/debit notes settle the invoice they reverse (Agst Ref).
    _vt_low = tally_vch_type.lower()
    _bill_type = ("Agst Ref" if _vt_low in ("payment", "receipt")
                  else "Agst Ref" if _vt_low in ("credit note", "debit note") else "New Ref")
    is_item_invoice = (
        invoice_subtype == "item_invoice"
        and stock_items
        and len(stock_items) > 0
    )
    ledger_xml = ""
    for entry in entries:
        ledger_name = entry.get("ledger_name", "")
        is_debit = entry.get("is_debit", True)
        amount = float(entry.get("amount", 0))
        bill_ref = entry.get("bill_ref", "")
        cost_centre = entry.get("cost_centre") or ""
        tally_amount = amount if not is_debit else -amount
        is_deemed_positive = "Yes" if is_debit else "No"
        bill_xml = ""
        if use_bill and bill_ref:
            bill_xml = f"""
            <BILLALLOCATIONS.LIST>
              <NAME>{_xml_escape(bill_ref)}</NAME>
              <BILLTYPE>{_bill_type}</BILLTYPE>
              <AMOUNT>{tally_amount:.2f}</AMOUNT>
            </BILLALLOCATIONS.LIST>"""
        cost_centre_xml = ""
        if cost_centre:
            cost_centre_xml = f"""
            <CATEGORYALLOCATIONS.LIST>
              <CATEGORY>Primary Cost Category</CATEGORY>
              <ISDEEMEDPOSITIVE>{is_deemed_positive}</ISDEEMEDPOSITIVE>
              <COSTCENTREALLOCATIONS.LIST>
                <NAME>{_xml_escape(cost_centre)}</NAME>
                <AMOUNT>{tally_amount:.2f}</AMOUNT>
              </COSTCENTREALLOCATIONS.LIST>
            </CATEGORYALLOCATIONS.LIST>"""
        ledger_xml += f"""
          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>{_xml_escape(ledger_name)}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{is_deemed_positive}</ISDEEMEDPOSITIVE>
            <AMOUNT>{tally_amount:.2f}</AMOUNT>{bill_xml}{cost_centre_xml}
          </ALLLEDGERENTRIES.LIST>"""

    is_invoice_type = invoice_subtype != "as_voucher" and tally_vch_type.lower() in ("sales", "purchase", "credit note", "debit note")
    if not is_invoice_type:
        obj_view = "Accounting Voucher View"
    else:
        obj_view = "Invoice Voucher View"
    if not is_item_invoice:
        # Consolidate duplicate ledger entries and find party ledger
        from collections import defaultdict as _dd
        _consolidated: dict[tuple, float] = _dd(float)
        _entry_meta: dict[tuple, dict] = {}
        for _e in entries:
            _k = (_e.get("ledger_name", ""), bool(_e.get("is_debit", True)), _e.get("bill_ref") or "", _e.get("cost_centre") or "")
            _amt = float(_e.get("amount", 0))
            _consolidated[_k] += -_amt if _k[1] else _amt
            if _k not in _entry_meta:
                _entry_meta[_k] = _e
        ledger_xml = ""
        # Resolve the party before writing rows so an earlier expense or tax
        # row cannot be mistaken for the party of a service invoice.
        party_name = next((e.get("ledger_name", "") for e in entries if e.get("bill_ref")), "")
        party_is_debit = tally_vch_type.lower() in ("sales", "debit note") if is_invoice_type else True
        if not party_name:
            party_name = next((e.get("ledger_name", "") for e in entries
                               if bool(e.get("is_debit", True)) == party_is_debit), "")
        # Invoice view imports native LedgerEntries. AllLedgerEntries is an
        # export projection; using it here can leave service invoices empty.
        ledger_tag = "LEDGERENTRIES.LIST" if is_invoice_type else "ALLLEDGERENTRIES.LIST"
        for (_ln, _is_dr, _ref_key, _cc_key), _ta in _consolidated.items():
            _idp = "Yes" if _is_dr else "No"
            _e = _entry_meta[(_ln, _is_dr, _ref_key, _cc_key)]
            _br = _e.get("bill_ref", "")
            _cc = _e.get("cost_centre") or ""
            _bxml = f"""
            <BILLALLOCATIONS.LIST>
              <NAME>{_xml_escape(_br)}</NAME>
              <BILLTYPE>{_bill_type}</BILLTYPE>
              <AMOUNT>{_ta:.2f}</AMOUNT>
            </BILLALLOCATIONS.LIST>""" if use_bill and _br else ""
            _cxml = f"""
            <CATEGORYALLOCATIONS.LIST>
              <CATEGORY>Primary Cost Category</CATEGORY>
              <ISDEEMEDPOSITIVE>{_idp}</ISDEEMEDPOSITIVE>
              <COSTCENTREALLOCATIONS.LIST>
                <NAME>{_xml_escape(_cc)}</NAME>
                <AMOUNT>{_ta:.2f}</AMOUNT>
              </COSTCENTREALLOCATIONS.LIST>
            </CATEGORYALLOCATIONS.LIST>""" if _cc else ""
            ledger_xml += f"""
          <{ledger_tag}>
            <LEDGERNAME>{_xml_escape(_ln)}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>{_idp}</ISDEEMEDPOSITIVE>
            {('<ISPARTYLEDGER>' + ('Yes' if _ln == party_name else 'No') + '</ISPARTYLEDGER>') if is_invoice_type else ''}
            <AMOUNT>{_ta:.2f}</AMOUNT>{_bxml}{_cxml}
          </{ledger_tag}>"""
        isinvoice_xml = "\n          <ISINVOICE>Yes</ISINVOICE>" if is_invoice_type else ""
        persistedview_xml = f"\n          <PERSISTEDVIEW>{obj_view}</PERSISTEDVIEW>" if is_invoice_type else ""
        party_xml = f"\n          <PARTYLEDGERNAME>{_xml_escape(party_name)}</PARTYLEDGERNAME>" if party_name else ""
        return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>Vouchers</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA>
      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <VOUCHER VCHTYPE="{tally_vch_type}" ACTION="{'Alter' if master_id else 'Create'}" OBJVIEW="{obj_view}">
          {('<MASTERID>' + str(master_id) + '</MASTERID>') if master_id else ''}
          <DATE>{tally_date}</DATE>
          <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>
          <NARRATION>{_xml_escape(narration)}</NARRATION>
          <VOUCHERTYPENAME>{tally_vch_type}</VOUCHERTYPENAME>{isinvoice_xml}{persistedview_xml}{party_xml}
          <VOUCHERNUMBER></VOUCHERNUMBER>
          <REFERENCE>{_xml_escape(reference)}</REFERENCE>{dispatch_tags}{ledger_xml}
        </VOUCHER>
      </TALLYMESSAGE>
    </REQUESTDATA>
  </IMPORTDATA></BODY>
</ENVELOPE>"""

    # Consolidate duplicate ledger entries (same ledger name, same ISDEEMEDPOSITIVE)
    from collections import defaultdict
    consolidated: dict[tuple, float] = defaultdict(float)
    entry_meta: dict[tuple, dict] = {}
    for entry in entries:
        ledger_name = entry.get("ledger_name", "")
        is_debit = entry.get("is_debit", True)
        amount = float(entry.get("amount", 0))
        tally_amount = amount if not is_debit else -amount
        key = (ledger_name, is_debit, entry.get("bill_ref") or "", entry.get("cost_centre") or "")
        consolidated[key] += tally_amount
        if key not in entry_meta:
            entry_meta[key] = entry
    ledger_xml = ""
    # Purchases and customer returns bring stock in; sales and supplier returns send it out.
    _is_purchase_inv = tally_vch_type.lower() in ("purchase", "credit note")
    party_ledger_name = next((e.get('ledger_name','') for e in entries if e.get('bill_ref')), '')
    if not party_ledger_name:
        party_ledger_name = next((e.get('ledger_name','') for e in entries
                                  if bool(e.get('is_debit',True)) != _is_purchase_inv), '')
    _stock_ledger = {"purchase": "Purchase Account", "sales": "Sales Account",
                     "credit note": "Sales Returns", "debit note": "Purchase Returns"}.get(tally_vch_type.lower(), "Sales Account")
    allocated_stock_ledgers = {str(item.get("ledger_name") or _stock_ledger).casefold() for item in stock_items or []}
    for (ledger_name, is_debit, ref_key, cc_key), tally_amount in consolidated.items():
        # Item invoices post the stock ledger through the stock-item allocation, so skip the voucher-level line.
        if is_item_invoice and ledger_name.casefold() in allocated_stock_ledgers and is_debit == _is_purchase_inv:
            continue
        _is_party_line = ledger_name == party_ledger_name
        is_deemed_positive = "Yes" if is_debit else "No"
        entry = entry_meta[(ledger_name, is_debit, ref_key, cc_key)]
        bill_ref = entry.get("bill_ref", "")
        cost_centre = entry.get("cost_centre") or ""
        bill_name = bill_ref or reference
        bill_type = _bill_type
        bill_xml = ""
        if use_bill and (bill_ref or (is_item_invoice and _is_party_line and _vt_low in ("sales", "purchase"))):
            bill_xml = f"""
            <BILLALLOCATIONS.LIST>
              <NAME>{_xml_escape(bill_name)}</NAME>
              <BILLTYPE>{bill_type}</BILLTYPE>
              <AMOUNT>{tally_amount:.2f}</AMOUNT>
            </BILLALLOCATIONS.LIST>"""
        cost_centre_xml = ""
        if cost_centre:
            cost_centre_xml = f"""
            <CATEGORYALLOCATIONS.LIST>
              <CATEGORY>Primary Cost Category</CATEGORY>
              <ISDEEMEDPOSITIVE>{is_deemed_positive}</ISDEEMEDPOSITIVE>
              <COSTCENTREALLOCATIONS.LIST>
                <NAME>{_xml_escape(cost_centre)}</NAME>
                <AMOUNT>{tally_amount:.2f}</AMOUNT>
              </COSTCENTREALLOCATIONS.LIST>
            </CATEGORYALLOCATIONS.LIST>"""
        _ltag = "LEDGERENTRIES.LIST" if is_item_invoice else "ALLLEDGERENTRIES.LIST"
        _rate_xml = ""
        if is_item_invoice and "%" in ledger_name:
            _rate = ledger_name.split("%")[0].split()[-1]
            _rate_xml = f'<RATEOFINVOICETAX.LIST TYPE="Number"><RATEOFINVOICETAX>{_rate}</RATEOFINVOICETAX></RATEOFINVOICETAX.LIST>'
        ledger_xml += f"""
          <{_ltag}>
            <LEDGERNAME>{_xml_escape(ledger_name)}</LEDGERNAME>
            {_rate_xml}
            <ISDEEMEDPOSITIVE>{is_deemed_positive}</ISDEEMEDPOSITIVE>
            {('<ISPARTYLEDGER>Yes</ISPARTYLEDGER>' if (is_item_invoice and _is_party_line) else '')}
            <AMOUNT>{tally_amount:.2f}</AMOUNT>{bill_xml}{cost_centre_xml}
          </{_ltag}>"""

    # Item Invoice XML — includes inventory allocation lines
    inventory_xml = ""
    # Sales: stock items are credits (not deemed positive, positive amounts). Purchases: debits.
    _inv_sales = tally_vch_type.lower() in ("sales", "debit note")
    _inv_deemed = "No" if _inv_sales else "Yes"
    _inv_sign = "" if _inv_sales else "-"
    for item in stock_items:
        name = _xml_escape(item.get("name") or "Item")
        qty = float(item.get("quantity") or 0)
        per = _xml_escape(item.get("per") or item.get("unit") or "Nos")
        rate = float(item.get("unit_price") or 0)
        amount = float(item.get("amount") or (qty * rate))
        item_cc = item.get("cost_centre") or ""
        batch_xml = ""
        if tally_vch_type.lower() in ('credit note','debit note') and (not item.get('godown') or not item.get('batch')):
            raise ValueError('Physical returns require a verified warehouse and batch')
        if item.get('godown'):
            batch_xml = f"""<BATCHALLOCATIONS.LIST>
              <GODOWNNAME>{_xml_escape(item['godown'])}</GODOWNNAME>
              <BATCHNAME>{_xml_escape(item.get('batch') or 'Primary Batch')}</BATCHNAME>
              <AMOUNT>{_inv_sign}{amount:.2f}</AMOUNT>
              <ACTUALQTY>{qty:.6f} {per}</ACTUALQTY>
              <BILLEDQTY>{qty:.6f} {per}</BILLEDQTY>
            </BATCHALLOCATIONS.LIST>"""
        item_cc_xml = ""
        if item_cc:
            item_cc_xml = f"""
              <CATEGORYALLOCATIONS.LIST>
                <CATEGORY>Primary Cost Category</CATEGORY>
                <ISDEEMEDPOSITIVE>{_inv_deemed}</ISDEEMEDPOSITIVE>
                <COSTCENTREALLOCATIONS.LIST>
                  <NAME>{_xml_escape(item_cc)}</NAME>
                  <AMOUNT>{_inv_sign}{amount:.2f}</AMOUNT>
                </COSTCENTREALLOCATIONS.LIST>
              </CATEGORYALLOCATIONS.LIST>"""
        inventory_xml += f"""
          <ALLINVENTORYENTRIES.LIST>
            <STOCKITEMNAME>{name}</STOCKITEMNAME>
            <ISDEEMEDPOSITIVE>{_inv_deemed}</ISDEEMEDPOSITIVE>
            <RATE>{rate:.6f}/{per}</RATE>
            <AMOUNT>{_inv_sign}{amount:.2f}</AMOUNT>
            <ACTUALQTY>{qty:.6f} {per}</ACTUALQTY>
            <BILLEDQTY>{qty:.6f} {per}</BILLEDQTY>{batch_xml}
            <ACCOUNTINGALLOCATIONS.LIST>
              <LEDGERNAME>{_xml_escape(item.get('ledger_name') or _stock_ledger)}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>{_inv_deemed}</ISDEEMEDPOSITIVE>
              <AMOUNT>{_inv_sign}{amount:.2f}</AMOUNT>{item_cc_xml}
            </ACCOUNTINGALLOCATIONS.LIST>
          </ALLINVENTORYENTRIES.LIST>"""

    party_xml = f"\n          <PARTYLEDGERNAME>{_xml_escape(party_ledger_name)}</PARTYLEDGERNAME>" if party_ledger_name else ""
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>Vouchers</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA>
      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <VOUCHER VCHTYPE="{tally_vch_type}" ACTION="{'Alter' if master_id else 'Create'}" OBJVIEW="{obj_view}">
          {('<MASTERID>' + str(master_id) + '</MASTERID>') if master_id else ''}
          <DATE>{tally_date}</DATE>
          <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>
          <NARRATION>{_xml_escape(narration)}</NARRATION>
          <VOUCHERTYPENAME>{tally_vch_type}</VOUCHERTYPENAME>
          <ISINVOICE>Yes</ISINVOICE>
          <PERSISTEDVIEW>Invoice Voucher View</PERSISTEDVIEW>{party_xml}
          <VOUCHERNUMBER></VOUCHERNUMBER>
          <REFERENCE>{_xml_escape(reference)}</REFERENCE>{dispatch_tags}{ledger_xml}{inventory_xml}
        </VOUCHER>
      </TALLYMESSAGE>
    </REQUESTDATA>
  </IMPORTDATA></BODY>
</ENVELOPE>"""


def _extract_voucher_number(response_text: str) -> str:
    try:
        root = ET.fromstring(response_text)
        for tag in ("LASTVCHID", "MASTERID", "VOUCHERNUMBER", "VCHNO"):
            el = root.find(f".//{tag}")
            if el is not None and el.text:
                return el.text.strip()
    except Exception:
        pass
    return ""


def _xml_escape(text: str) -> str:
    return (
        str(text).replace("&", "&amp;").replace("<", "&lt;")
        .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")
    )


def _guess_ledger_group(ledger_name: str, is_debit: bool, voucher_type: str) -> str:
    name_lower = ledger_name.lower()
    vtype = (voucher_type or "").lower()
    # Name-based patterns (highest priority)
    if any(k in name_lower for k in ("cash", "petty cash")):
        return "Cash-in-Hand"
    if any(k in name_lower for k in ("bank", "hdfc", "icici", "axis", "sbi", "emirates", "nbd", "fab", "adcb", "enbd")):
        return "Bank Accounts"
    if any(k in name_lower for k in ("vat", "gst", "tax", "duty", "tds", "withholding", "excise")):
        return "Duties & Taxes"
    if any(k in name_lower for k in ("salary", "wages", "payroll")):
        return "Indirect Expenses"
    if any(k in name_lower for k in ("sales", "revenue", "income", "turnover", "service income", "consulting")):
        return "Sales Accounts"
    if any(k in name_lower for k in ("purchase", "cost of goods", "cogs", "raw material")):
        return "Purchase Accounts"
    if any(k in name_lower for k in ("courier", "freight", "forwarding", "transport", "shipping")):
        return "Direct Expenses"
    if any(k in name_lower for k in ("expense", "overhead", "rent", "utility", "telephone",
                                      "postage", "printing", "repair", "maintenance", "insurance",
                                      "commission", "advertisement", "service charge", "discount allowed")):
        return "Indirect Expenses"
    if any(k in name_lower for k in ("discount received", "interest received", "other income")):
        return "Indirect Incomes"
    # Voucher-type-based fallback for party ledgers
    if vtype in ("sales", "credit note"):
        return "Sundry Debtors" if is_debit else "Sales Accounts"
    if vtype in ("purchase", "debit note"):
        return "Purchase Accounts" if is_debit else "Sundry Creditors"
    if vtype == "payment":
        return "Sundry Creditors" if is_debit else "Bank Accounts"
    if vtype == "receipt":
        return "Bank Accounts" if is_debit else "Sundry Debtors"
    # Generic fallback
    return "Sundry Debtors" if is_debit else "Sundry Creditors"


def _create_ledger_xml(company: str, ledger_name: str, under_group: str,
                        trn: str = "", country: str = "") -> str:
    trn_xml = f"\n          <VATTINNUMBER>{_xml_escape(trn)}</VATTINNUMBER>" if trn else ""
    country_xml = f"\n          <COUNTRYOFRESIDENCE>{_xml_escape(country)}</COUNTRYOFRESIDENCE>" if country else ""
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>All Masters</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA>
      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <LEDGER NAME="{_xml_escape(ledger_name)}" ACTION="Create" RESERVED="No">
          <NAME>{_xml_escape(ledger_name)}</NAME>
          <PARENT>{_xml_escape(under_group)}</PARENT>{trn_xml}{country_xml}
        </LEDGER>
      </TALLYMESSAGE>
    </REQUESTDATA>
  </IMPORTDATA></BODY>
</ENVELOPE>"""


def _create_stock_item_xml(company: str, item_name: str, uom: str, parent: str, batchwise: bool = False) -> str:
    # Primary is a reserved root, not a stored StockGroup named "Primary".
    # Tally's import convention for that root is an empty parent.
    native_parent = "" if parent.strip().casefold() == "primary" else parent
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>All Masters</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA>
      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <STOCKITEM NAME="{_xml_escape(item_name)}" ACTION="Create">
          <NAME>{_xml_escape(item_name)}</NAME>
          <PARENT>{_xml_escape(native_parent)}</PARENT>
          <BASEUNITS>{_xml_escape(uom)}</BASEUNITS>
          <ISBATCHWISEON>{"Yes" if batchwise else "No"}</ISBATCHWISEON>
        </STOCKITEM>
      </TALLYMESSAGE>
    </REQUESTDATA>
  </IMPORTDATA></BODY>
</ENVELOPE>"""


def _create_stock_group_xml(company: str, group_name: str) -> str:
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>All Masters</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA>
      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <STOCKGROUP NAME="{_xml_escape(group_name)}" ACTION="Create">
          <NAME>{_xml_escape(group_name)}</NAME>
        </STOCKGROUP>
      </TALLYMESSAGE>
    </REQUESTDATA>
  </IMPORTDATA></BODY>
</ENVELOPE>"""


def _create_unit_xml(company: str, unit_name: str, decimal_places: int = 6) -> str:
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    <REQUESTDESC>
      <REPORTNAME>All Masters</REPORTNAME>
      <STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
    </REQUESTDESC>
    <REQUESTDATA>
      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <UNIT NAME="{_xml_escape(unit_name)}" ACTION="Create">
          <NAME>{_xml_escape(unit_name)}</NAME>
          <ISSIMPLEUNIT>Yes</ISSIMPLEUNIT>
          <DECIMALPLACES>{decimal_places}</DECIMALPLACES>
        </UNIT>
      </TALLYMESSAGE>
    </REQUESTDATA>
  </IMPORTDATA></BODY>
</ENVELOPE>"""


async def _ensure_stock_items_via_tunnel(company, client_obj, stock_items):
    """Compatibility guard: posting cannot create inventory masters."""
    raise RuntimeError("Prepare and verify inventory through company Tally Setup before posting")


def _ensure_ledgers_exist_async_wrapper(company, client, entries, voucher_type):
    created = []
    for entry in entries:
        ledger_name = entry.get("ledger_name", "").strip()
        if not ledger_name:
            continue
        is_debit = entry.get("is_debit", True)
        under_group = _guess_ledger_group(ledger_name, is_debit, voucher_type)
        xml = _create_ledger_xml(company, ledger_name, under_group)
        try:
            response = _post_tally_xml(client.tally_host or "localhost", client.tally_port or 9000, xml)
            if "LINEERROR" in response or "IMPORTERROR" in response:
                raise RuntimeError(f"Could not create ledger '{ledger_name}': {response}")
            root = ET.fromstring(response)
            created_el = root.find(".//CREATED")
            if created_el is not None and created_el.text and int(created_el.text) > 0:
                created.append(ledger_name)
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(f"Error creating ledger '{ledger_name}': {str(e)}")
    return created

async def _ensure_ledgers_via_tunnel(company, client_obj, entries, voucher_type, party_data: dict | None = None, party_name: str | None = None):
    """Create any ledger the voucher uses that Tally doesn't have yet. Raises if one can't be created.
    party_data: optional dict with vendor_name/vendor_trn/buyer_name/buyer_trn for TRN passthrough."""
    from app.core.tally_routing import route_tally_xml
    from app.services.linked_tally import TallyGateway, inventory_key, txt
    from datetime import date
    gateway = TallyGateway(client_obj, company, date.today(), date.today())
    bound_guid = (getattr(client_obj, 'tally_setup', None) or {}).get('company_guid')
    if bound_guid:
        identity = await gateway.object('Company', company, ['Name', 'GUID'])
        if txt(identity, 'GUID') != bound_guid:
            raise RuntimeError('The connected Tally company changed; no ledgers were created')
    nodes = await gateway.collection('PostingLedgerNames', 'Ledger', ['Name', 'Parent'])
    existing = set()
    for node in nodes:
        key = inventory_key(txt(node, 'NAME') or node.get('NAME', ''))
        if key in existing:
            raise RuntimeError('Tally returned ambiguous ledger names; no masters were changed')
        existing.add(key)
    created = []
    failed = []
    # Build TRN lookup: ledger_name -> trn
    _trn_map: dict[str, str] = {}
    if party_data:
        if party_data.get("vendor_name") and party_data.get("vendor_trn"):
            _trn_map[party_data["vendor_name"].strip().lower()] = party_data["vendor_trn"]
        if party_data.get("buyer_name") and party_data.get("buyer_trn"):
            _trn_map[party_data["buyer_name"].strip().lower()] = party_data["buyer_trn"]
    for entry in entries:
        ledger_name = entry.get("ledger_name", "").strip()
        if not ledger_name:
            continue
        # Tally may interpret Create for an existing name as an alteration.
        # Reuse its company master rather than overwriting it with heuristics.
        if inventory_key(ledger_name) in existing:
            continue
        is_debit = entry.get("is_debit", True)
        under_group = _guess_ledger_group(ledger_name, is_debit, voucher_type)
        # A counterparty's business name may contain Maintenance, Transport,
        # Sales or Bank. Its verified role takes precedence over such keywords.
        if party_name and ' '.join(ledger_name.casefold().split()) == ' '.join(party_name.casefold().split()):
            party_group = {'sales': 'Sundry Debtors', 'receipt': 'Sundry Debtors',
                'credit note': 'Sundry Debtors', 'purchase': 'Sundry Creditors',
                'payment': 'Sundry Creditors', 'debit note': 'Sundry Creditors'}.get((voucher_type or '').lower().replace('_', ' '))
            if party_group:
                under_group = party_group
        trn = _trn_map.get(ledger_name.lower(), "")
        xml = _create_ledger_xml(company, ledger_name, under_group, trn=trn)
        try:
            response = await route_tally_xml(client_obj, xml)
        except ConnectionError:
            raise  # PC offline: let the caller queue the voucher
        except Exception as e:
            failed.append(f"'{ledger_name}': {e}")
            continue
        if "LINEERROR" in response or "IMPORTERROR" in response:
            if "already" in response.lower():
                continue  # already exists in Tally
            line = re.search(r"<LINEERROR>(.*?)</LINEERROR>", response, re.S)
            failed.append(f"'{ledger_name}': {(line.group(1).strip() if line else 'Tally rejected the ledger')}")
            continue
        try:
            root = ET.fromstring(response)
            created_el = root.find(".//CREATED")
            if created_el is not None and created_el.text and int(created_el.text) > 0:
                created.append(ledger_name)
                existing.add(inventory_key(ledger_name))
        except ET.ParseError:
            failed.append(f"'{ledger_name}': invalid response from Tally")
    if failed:
        raise RuntimeError(
            "Could not create ledger(s) in Tally, so the voucher was not posted. "
            "Fix them in Tally or in Clearbook Settings > Ledgers, then post again: "
            + "; ".join(failed)
        )
    return created

# Backward-compatible wrapper: accepts (company, host, port, entries, voucher_type)
class _TallyConfig:
    def __init__(self, host, port):
        self.tally_host = host
        self.tally_port = port

def _ensure_ledgers_exist(company, host, port, entries, voucher_type):
    client = _TallyConfig(host, port)
    return _ensure_ledgers_exist_async_wrapper(company, client, entries, voucher_type)


# ── Ledger push ───────────────────────────────────────────────────────────────

@router.post("/push-ledgers/{client_id}")
async def push_ledgers_to_tally(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Bulk-push all active tenant ledgers to Tally as masters."""
    from app.models.ledger import Ledger

    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")

    company = client.tally_company or ""
    if not company:
        raise HTTPException(422, "No Tally company configured for this client. Set it in Tally Settings first.")

    ledger_result = await db.execute(
        select(Ledger).where(
            Ledger.tenant_id == current_user.tenant_id,
            Ledger.is_active == True,
        ).order_by(Ledger.name)
    )
    ledgers = ledger_result.scalars().all()

    if not ledgers:
        return {"pushed": 0, "created": 0, "already_exists": 0, "errors": [],
                "message": "No active ledgers found — add ledgers first."}

    created, already_exists, errors = [], [], []

    for ledger in ledgers:
        xml = _create_ledger_xml(company, ledger.tally_name, ledger.group or "Sundry Creditors")
        try:
            response = await route_tally_xml(client, xml)
            # LINEERROR / IMPORTERROR usually means ledger already exists — non-fatal
            if "LINEERROR" in response or "IMPORTERROR" in response:
                already_exists.append(ledger.tally_name)
                continue
            root = ET.fromstring(response)
            created_el = root.find(".//CREATED")
            if created_el is not None and created_el.text and int(created_el.text) > 0:
                created.append(ledger.tally_name)
            else:
                already_exists.append(ledger.tally_name)
        except Exception as e:
            errors.append({"ledger": ledger.tally_name, "error": str(e)})

    return {
        "pushed": len(ledgers),
        "created": len(created),
        "already_exists": len(already_exists),
        "errors": errors,
        "created_names": created,
        "message": (
            f"Pushed {len(ledgers)} ledgers — "
            f"{len(created)} created, {len(already_exists)} already existed"
            + (f", {len(errors)} errors" if errors else "")
        ),
    }


def _apply_dispatch(narration, dispatch):
    """Reference-only invoice headers. Linked stock notes use a separate workflow."""
    if not dispatch:
        return narration, ""
    tags = ""
    notes = [n for n in (dispatch.get("delivery_note_nos") or []) if n]
    if notes:
        for note in dispatch.get("delivery_notes") or []:
            number = _xml_escape(str(note.get("delivery_note_no") or ""))
            shipping_date = str(note.get("date") or "").replace("-", "")
            tags += f"<BASICSHIPDELIVERYNOTE.LIST><BASICSHIPDELIVERYNOTE>{number}</BASICSHIPDELIVERYNOTE><BASICSHIPPINGDATE>{shipping_date}</BASICSHIPPINGDATE></BASICSHIPDELIVERYNOTE.LIST>"
    if dispatch.get("dispatch_doc_no"):
        tags += f"\n          <BASICSHIPDOCUMENTNO>{_xml_escape(dispatch['dispatch_doc_no'])}</BASICSHIPDOCUMENTNO>"
    if dispatch.get("dispatched_through"):
        tags += f"\n          <BASICSHIPPEDBY>{_xml_escape(dispatch['dispatched_through'])}</BASICSHIPPEDBY>"
    if dispatch.get("destination"):
        tags += f"\n          <BASICFINALDESTINATION>{_xml_escape(dispatch['destination'])}</BASICFINALDESTINATION>"
    first = (dispatch.get("delivery_notes") or [{}])[0]
    for key, tag in (("bill_of_lading_no", "BASICBILLOFLADINGNO"), ("motor_vehicle_no", "BASICMOTORVEHICLENO")):
        if first.get(key):
            tags += f"<{tag}>{_xml_escape(str(first[key]))}</{tag}>"
    lines = [l for l in (dispatch.get("narration_lines") or []) if l]
    if lines:
        narration = "\n".join(([narration] if narration else []) + lines)
    return narration, tags


def _dispatch_payload(delivery_notes=None, legacy_text=None, receipt_notes=None):
    """Turn stored delivery notes (or the legacy free-text dispatch field) into voucher XML inputs."""
    from app.services.trading_details import normalize_delivery_notes
    from app.services.trading_details import normalize_receipt_notes
    if delivery_notes and receipt_notes:
        raise ValueError("An invoice cannot contain both sales deliveries and purchase receipts")
    receipts = normalize_receipt_notes(receipt_notes)
    notes = [{**n, "delivery_note_no": n["receipt_note_no"]} for n in receipts] if receipts else normalize_delivery_notes(delivery_notes)
    # An invoice has one native header. Never silently pick the first conflicting value.
    for key in ("dispatch_doc_no", "dispatched_through", "destination", "bill_of_lading_no", "motor_vehicle_no"):
        values = {str(n.get(key) or "").strip() for n in notes}
        if len(values) > 1:
            raise ValueError(f"Different {key.replace('_', ' ')} values require separate linked Tally notes")
    if any(n.get(k) for n in notes for k in ("carrier_name", "bill_of_lading_date", "consignee_name", "consignee_address", "consignee_state", "consignee_country")):
        raise ValueError("Complete carrier/consignee details require the verified linked Tally note workflow")
    if not notes:
        if legacy_text:
            return {"delivery_note_nos": [], "narration_lines": [f"Dispatch: {legacy_text}"]}
        return None
    lines = []
    for d in notes:
        # DN token only when a real number exists. Strip placeholder dashes.
        number = (d.get("delivery_note_no") or "").strip()
        if number in ("-", "—", "N/A", "n/a", "none", "None"):
            number = ""
        parts = [f"{'RN' if receipts else 'DN'} {number}"] if number else []
        for label, key in (("date", "date"), ("dispatch doc", "dispatch_doc_no"), ("via", "dispatched_through"),
                           ("destination", "destination"), ("carrier", "carrier_name"),
                           ("B/L", "bill_of_lading_no"), ("vehicle", "motor_vehicle_no"),
                           ("consignee", "consignee_name"), ("address", "consignee_address"), ("notes", "notes")):
            if d.get(key):
                parts.append(f"{label} {d[key]}")
        if parts:
            lines.append(" | ".join(parts))
    first = notes[0]
    return {
        "delivery_notes": notes,
        "delivery_note_nos": [d.get("delivery_note_no") for d in notes if d.get("delivery_note_no")],
        "dispatch_doc_no": first.get("dispatch_doc_no"),
        "dispatched_through": first.get("dispatched_through"),
        "destination": first.get("destination"),
        "narration_lines": lines,
    }
