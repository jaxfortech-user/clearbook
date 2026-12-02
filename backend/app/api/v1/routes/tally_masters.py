"""
Tally Prime — Push Masters
POST /api/v1/tally-masters/push
POST /api/v1/tally-masters/push-standard
GET  /api/v1/tally-masters/preview/{client_id}
"""

import json
import requests
import xml.etree.ElementTree as ET
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user
from app.db.base import get_db
from app.models.client import Client
from app.models.user import User
from app.models.voucher import Voucher
from app.api.v1.routes.tally import _xml_escape, _post_tally_xml

router = APIRouter()

class PushMastersRequest(BaseModel):
    client_id: int
    include_stock_groups: bool = True
    include_vat_ledgers: bool = True
    include_cost_centres: bool = True
    include_party_ledgers: bool = True
    include_stock_items: bool = True

class MasterResult(BaseModel):
    name: str
    master_type: str
    status: str
    tally_response: str = ""

class PushMastersResponse(BaseModel):
    client_id: int
    tally_company: str
    total: int
    created: int
    already_exists: int
    errors: int
    results: list[MasterResult]

_STANDARD_GROUPS = [
    {"name": "Safety Equipment",  "parent": "Stock-in-Hand"},
    {"name": "Lifting Equipment", "parent": "Stock-in-Hand"},
    {"name": "Office Supplies",   "parent": "Stock-in-Hand"},
]

_STANDARD_VAT_LEDGERS = [
    {"name": "Output VAT 5%", "parent": "Duties & Taxes", "duty_type": "VAT", "is_debit": False},
    {"name": "Input VAT 5%",  "parent": "Duties & Taxes", "duty_type": "VAT", "is_debit": True},
]

_STANDARD_COST_CENTRES = ["General & Administration", "Sales & Marketing", "Operations"]


def _build_import_envelope(company: str, messages: str) -> str:
    return f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>All Masters</REPORTNAME>
        <STATICVARIABLES><SVCURRENTCOMPANY>{_xml_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>{messages}</REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""


def _ledger_xml(name, parent, trn="", opening_balance=0.0, is_debit=False,
                duty_type="", bank_account_no="", bank_name="", is_billwise=True):
    n, p = _xml_escape(name), _xml_escape(parent)
    bal_sign = "-" if is_debit else ""
    trn_line = f"<TAXREGISTRATIONNUMBER>{_xml_escape(trn)}</TAXREGISTRATIONNUMBER>" if trn else ""
    duty_line = f"<TAXTYPE>{_xml_escape(duty_type)}</TAXTYPE>" if duty_type else ""
    billwise = "<ISBILLWISEON>Yes</ISBILLWISEON>" if is_billwise else "<ISBILLWISEON>No</ISBILLWISEON>"
    bank_line = f"<BANKACNO>{_xml_escape(bank_account_no)}</BANKACNO><BANKNAME>{_xml_escape(bank_name)}</BANKNAME>" if bank_account_no else ""
    opening = f"<OPENINGBALANCE>{bal_sign}{abs(opening_balance):.2f}</OPENINGBALANCE>" if opening_balance else ""
    return f"""<TALLYMESSAGE xmlns:UDF="TallyUDF">
  <LEDGER NAME="{n}" ACTION="Create">
    <NAME>{n}</NAME><PARENT>{p}</PARENT>
    {trn_line}{duty_line}{billwise}{bank_line}{opening}
  </LEDGER>
</TALLYMESSAGE>"""


def _stock_group_xml(name, parent="Primary"):
    n, p = _xml_escape(name), _xml_escape(parent)
    return f"""<TALLYMESSAGE xmlns:UDF="TallyUDF">
  <STOCKGROUP NAME="{n}" ACTION="Create">
    <NAME>{n}</NAME><PARENT>{p}</PARENT><ISADDABLE>Yes</ISADDABLE>
  </STOCKGROUP>
</TALLYMESSAGE>"""


def _stock_item_xml(name, parent, unit, rate=0.0):
    n, p, u = _xml_escape(name), _xml_escape(parent), _xml_escape(unit)
    rate_line = f"<STANDARDCOST>{rate:.2f} / {u}</STANDARDCOST>" if rate else ""
    return f"""<TALLYMESSAGE xmlns:UDF="TallyUDF">
  <STOCKITEM NAME="{n}" ACTION="Create">
    <NAME>{n}</NAME><PARENT>{p}</PARENT><BASEUNITS>{u}</BASEUNITS>
    {rate_line}<OPENINGBALANCE>0 {u}</OPENINGBALANCE><OPENINGVALUE>0</OPENINGVALUE>
  </STOCKITEM>
</TALLYMESSAGE>"""


def _cost_centre_xml(name):
    n = _xml_escape(name)
    return f"""<TALLYMESSAGE xmlns:UDF="TallyUDF">
  <COSTCENTRE NAME="{n}" ACTION="Create">
    <NAME>{n}</NAME><PARENT>Primary Cost Centre</PARENT><CATEGORY>Primary Cost Category</CATEGORY>
  </COSTCENTRE>
</TALLYMESSAGE>"""


def _unit_xml(name, formal_name=""):
    n, fn = _xml_escape(name), _xml_escape(formal_name or name)
    return f"""<TALLYMESSAGE xmlns:UDF="TallyUDF">
  <UNIT NAME="{n}" ACTION="Create">
    <NAME>{n}</NAME><FORMALNAME>{fn}</FORMALNAME><ISSIMPLEUNIT>Yes</ISSIMPLEUNIT>
  </UNIT>
</TALLYMESSAGE>"""


def _parse_tally_resp(resp_xml):
    try:
        root = ET.fromstring(resp_xml)
        err = root.find(".//LINEERROR")
        if err is not None and err.text:
            msg = err.text.strip()
            if "already exists" in msg.lower() or "duplicate" in msg.lower():
                return "already_exists", msg
            return "error", msg
        created = root.find(".//CREATED")
        if created is not None and created.text and int(created.text.strip()) > 0:
            return "created", f"Created: {created.text.strip()}"
        altered = root.find(".//ALTERED")
        if altered is not None and altered.text and int(altered.text.strip()) > 0:
            return "already_exists", "Already exists"
        return "created", resp_xml[:200]
    except Exception as e:
        return "error", str(e)


def _push_one(host, port, company, xml_body, name, master_type):
    envelope = _build_import_envelope(company, xml_body)
    try:
        resp = _post_tally_xml(host, port, envelope)
        status, msg = _parse_tally_resp(resp)
        return MasterResult(name=name, master_type=master_type, status=status, tally_response=msg)
    except requests.exceptions.ConnectionError:
        return MasterResult(name=name, master_type=master_type, status="error",
                            tally_response="Cannot connect to Tally")
    except Exception as e:
        return MasterResult(name=name, master_type=master_type, status="error", tally_response=str(e))


def _collect_masters(vouchers):
    party_ledgers, stock_items, cost_centres = {}, {}, set()
    for v in vouchers:
        if v.party_name and v.party_name.strip():
            pname = v.party_name.strip()
            vtype = (v.voucher_type or "").lower()
            group = "Sundry Debtors" if vtype in ("sales", "receipt") else "Sundry Creditors"
            if pname not in party_ledgers:
                party_ledgers[pname] = {"group": group, "trn": v.party_trn or ""}
            if v.party_trn:
                party_ledgers[pname]["trn"] = v.party_trn
        try:
            for entry in json.loads(v.ledger_entries or "[]"):
                lname = entry.get("ledger_name", "").strip()
                if not lname or "vat" in lname.lower() or lname == v.party_name:
                    continue
                if any(k in lname.lower() for k in ("bank", "current account", "fab", "enbd", "adcb", "mashreq")):
                    if lname not in party_ledgers:
                        party_ledgers[lname] = {"group": "Bank Accounts", "trn": ""}
        except Exception:
            pass
        try:
            for item in json.loads(v.line_items or "[]"):
                iname = item.get("item_name", "").strip()
                if iname and iname not in stock_items:
                    stock_items[iname] = {"unit": item.get("unit", "Nos"), "rate": float(item.get("rate", 0.0)), "group": "Safety Equipment"}
        except Exception:
            pass
        try:
            cc = json.loads(v.cost_centre or "{}")
            if isinstance(cc, dict) and cc.get("name"):
                cost_centres.add(cc["name"].strip())
        except Exception:
            pass
    return {"party_ledgers": party_ledgers, "stock_items": stock_items, "cost_centres": cost_centres}


@router.post("/push", response_model=PushMastersResponse)
def push_masters(payload: PushMastersRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    client = db.query(Client).filter(Client.id == payload.client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if not client.tally_company:
        raise HTTPException(status_code=400, detail="Tally company name not set")

    host, port, company = client.tally_host or "localhost", client.tally_port or 9000, client.tally_company
    results = []
    vouchers = db.query(Voucher).filter(Voucher.client_id == payload.client_id).all()
    masters = _collect_masters(vouchers)

    units = {"Nos", "Meters", "Kg", "Sets", "Lumpsum", "Month"}
    for item in masters["stock_items"].values():
        units.add(item.get("unit", "Nos"))
    formal = {"Nos": "Numbers", "Kg": "Kilograms", "Lumpsum": "Lumpsum"}
    for unit in sorted(units):
        results.append(_push_one(host, port, company, _unit_xml(unit, formal.get(unit, unit)), unit, "Unit"))

    if payload.include_stock_groups:
        for grp in _STANDARD_GROUPS:
            results.append(_push_one(host, port, company, _stock_group_xml(grp["name"], grp["parent"]), grp["name"], "StockGroup"))

    if payload.include_vat_ledgers:
        for vl in _STANDARD_VAT_LEDGERS:
            results.append(_push_one(host, port, company, _ledger_xml(vl["name"], vl["parent"], duty_type=vl["duty_type"], is_debit=vl["is_debit"], is_billwise=False), vl["name"], "Ledger"))

    if payload.include_cost_centres:
        for cc in sorted(set(_STANDARD_COST_CENTRES) | masters["cost_centres"]):
            results.append(_push_one(host, port, company, _cost_centre_xml(cc), cc, "CostCentre"))

    if payload.include_party_ledgers:
        for name, info in masters["party_ledgers"].items():
            results.append(_push_one(host, port, company, _ledger_xml(name, info["group"], trn=info.get("trn", ""), is_billwise=(info["group"] != "Bank Accounts")), name, "Ledger"))

    if payload.include_stock_items:
        for name, info in masters["stock_items"].items():
            results.append(_push_one(host, port, company, _stock_item_xml(name, info.get("group", "Primary"), info.get("unit", "Nos"), info.get("rate", 0.0)), name, "StockItem"))

    created = sum(1 for r in results if r.status == "created")
    exists  = sum(1 for r in results if r.status == "already_exists")
    errors  = sum(1 for r in results if r.status == "error")
    return PushMastersResponse(client_id=payload.client_id, tally_company=company,
                                total=len(results), created=created, already_exists=exists,
                                errors=errors, results=results)


@router.post("/push-standard", response_model=PushMastersResponse)
def push_standard_masters(client_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return push_masters(PushMastersRequest(client_id=client_id, include_party_ledgers=False, include_stock_items=False), db=db, current_user=current_user)


@router.get("/preview/{client_id}")
def preview_masters(client_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    vouchers = db.query(Voucher).filter(Voucher.client_id == client_id).all()
    masters = _collect_masters(vouchers)
    return {
        "client_id": client_id,
        "tally_company": client.tally_company,
        "voucher_count": len(vouchers),
        "standard": {
            "units": ["Nos", "Meters", "Kg", "Sets", "Lumpsum", "Month"],
            "stock_groups": [g["name"] for g in _STANDARD_GROUPS],
            "vat_ledgers": [v["name"] for v in _STANDARD_VAT_LEDGERS],
            "cost_centres": _STANDARD_COST_CENTRES,
        },
        "from_vouchers": {
            "party_ledgers": [{"name": n, "group": i["group"], "trn": i.get("trn", "")} for n, i in masters["party_ledgers"].items()],
            "stock_items": [{"name": n, "unit": i["unit"], "rate": i["rate"]} for n, i in masters["stock_items"].items()],
            "cost_centres": sorted(masters["cost_centres"]),
        },
    }
