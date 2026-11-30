"""
Push standard Tally masters (ledgers, groups) needed by Clearbook vouchers.
"""
import logging
import xml.etree.ElementTree as ET

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.tally_routing import route_tally_xml
from app.models.client import Client
from app.models.user import User

logger = logging.getLogger(__name__)
router = APIRouter()

# Standard ledgers required for UAE VAT bookkeeping in TallyPrime.
# Format: (ledger_name, parent_group)
STANDARD_LEDGERS = [
    # VAT / tax ledgers — both names used in UAE practice
    ("Output VAT 5%",             "Duties & Taxes"),
    ("Input VAT 5%",              "Duties & Taxes"),
    ("VAT Payable",               "Duties & Taxes"),
    # Common revenue / expense groups
    ("Sales Account",             "Sales Accounts"),
    ("Purchase Account",          "Purchase Accounts"),
    ("Sales Return",              "Sales Accounts"),
    ("Purchase Return",           "Purchase Accounts"),
    # Service expense ledgers
    ("Service Charges",           "Indirect Expenses"),
    ("Freight & Forwarding Charges", "Direct Expenses"),
    ("Discount Allowed",          "Indirect Expenses"),
    ("Discount Received",         "Indirect Incomes"),
    ("Other Income",              "Indirect Incomes"),
    ("Other Expenses",            "Indirect Expenses"),
    # Bank / cash (generic — clients may rename)
    ("Cash",                      "Cash-in-Hand"),
    ("Bank Account",              "Bank Accounts"),
    # Opening stock
    ("Opening Stock",             "Stock-in-Hand"),
]


def _make_ledger_xml(company: str, name: str, parent: str) -> str:
    return f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>All Masters</REPORTNAME>
        <STATICVARIABLES>
          <SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY>
        </STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <LEDGER NAME="{name}" RESERVEDNAME="" ACTION="Create" OBJVIEW="Ledger Voucher View">
            <NAME>{name}</NAME>
            <PARENT>{parent}</PARENT>
            <ISBILLWISEON>No</ISBILLWISEON>
            <ISCOSTCENTRESON>No</ISCOSTCENTRESON>
          </LEDGER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""


def _parse_tally_response(xml_text: str) -> tuple[bool, str]:
    """Return (success, message) from a Tally import response."""
    try:
        root = ET.fromstring(xml_text)
        # Real errors carry text. Tally returns <ERRORS>0</ERRORS> on success, so "0" is not an error.
        line_err = root.find(".//LINEERROR")
        if line_err is not None and (line_err.text or "").strip():
            txt = line_err.text.strip()
            if "already" in txt.lower():
                return True, "exists"
            return False, txt
        errs = root.find(".//ERRORS")
        if errs is not None and (errs.text or "").strip() not in ("", "0"):
            return False, f"Tally reported {errs.text.strip()} error(s)"
        # Check CREATED / ALTERED count
        created_el = root.find(".//CREATED")
        altered_el = root.find(".//ALTERED")
        created = int(created_el.text) if created_el is not None and created_el.text else 0
        altered = int(altered_el.text) if altered_el is not None and altered_el.text else 0
        if created > 0 or altered > 0:
            return True, "created"
        return True, "exists"
    except ET.ParseError:
        return False, "Invalid XML response from Tally"


@router.post("/push-standard")
async def push_standard_masters(
    client_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Push all standard ledger masters to the client's TallyPrime company.
    Safe to run multiple times — existing ledgers are silently skipped.
    """
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    if not client.tally_company:
        raise HTTPException(
            status_code=400,
            detail="Tally company name not configured for this client",
        )

    # Always seed Clearbook DB first — no Tally connection needed
    from app.api.v1.tally import _seed_standard_ledgers
    db_seeded = await _seed_standard_ledgers(client.tenant_id, db)

    # Attempt Tally push; skip gracefully if connector is not connected
    tally_connected = True
    created = 0
    already_exists = 0
    errors: list[str] = []

    for name, parent in STANDARD_LEDGERS:
        xml = _make_ledger_xml(client.tally_company, name, parent)
        try:
            response = await route_tally_xml(client, xml)
            ok, status = _parse_tally_response(response)
            if ok and status == "created":
                created += 1
            elif ok:
                already_exists += 1
            else:
                errors.append(f"{name}: {status}")
        except ConnectionError:
            tally_connected = False
            break
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    # Also push the tenant's own ledgers (seeded or added by hand) that are not in the standard list
    from app.models.ledger import Ledger
    standard_names = {name for name, _ in STANDARD_LEDGERS}
    ledger_rows = (await db.execute(
        select(Ledger).where(Ledger.tenant_id == client.tenant_id, Ledger.is_active == True)
    )).scalars().all()
    for row in ledger_rows:
        if not row.tally_name or row.tally_name in standard_names or not tally_connected:
            continue
        xml = _make_ledger_xml(client.tally_company, row.tally_name, row.group or "Sundry Creditors")
        try:
            response = await route_tally_xml(client, xml)
            ok, status = _parse_tally_response(response)
            if ok and status == "created":
                created += 1
            elif ok:
                already_exists += 1
            else:
                errors.append(f"{row.tally_name}: {status}")
        except ConnectionError:
            tally_connected = False
            break
        except Exception as exc:
            errors.append(f"{row.tally_name}: {exc}")

    return {
        "db_seeded": db_seeded,
        "tally_connected": tally_connected,
        "created": created,
        "already_exists": already_exists,
        "errors": errors,
    }
