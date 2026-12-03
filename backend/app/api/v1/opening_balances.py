"""Opening balances: post the books-beginning opening journal to Tally from Clearbook.

Posted once per client. Ledgers are created with explicit Tally groups (not guessed),
the journal is dated on the books-beginning date, and the client is marked as posted.
"""
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal
from typing import List, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, tenant_filter
from app.core.tally_routing import route_tally_xml
from app.models.client import Client
from app.api.v1.tally import _build_voucher_xml, _create_ledger_xml

router = APIRouter()


class OpeningLine(BaseModel):
    ledger: str = Field(min_length=1)
    group: str = Field(min_length=1)  # Tally parent group, e.g. "Bank Accounts"
    type: Literal["debit", "credit"]
    amount: Decimal = Field(gt=0)


class OpeningBalancesRequest(BaseModel):
    books_begin: date
    lines: List[OpeningLine] = Field(min_length=2)
    narration: str = "Opening balances - books beginning"


def _tally_error(text: str) -> str:
    m = re.search(r"<LINEERROR>(.*?)</LINEERROR>", text, re.S)
    return m.group(1).strip() if m else "Tally rejected the request"


async def _ensure_opening_ledgers(client, company: str, lines: List[OpeningLine]) -> None:
    failed = []
    for line in lines:
        try:
            resp = await route_tally_xml(client, _create_ledger_xml(company, line.ledger, line.group))
        except ConnectionError:
            raise HTTPException(503, "Tally PC is offline. Opening balances were not posted.")
        if "LINEERROR" in resp or "IMPORTERROR" in resp:
            if "already" in resp.lower():
                continue
            failed.append(f"'{line.ledger}': {_tally_error(resp)}")
    if failed:
        raise HTTPException(422, "Could not create ledger(s) in Tally; opening balances not posted: " + "; ".join(failed))


@router.post("/{client_id}/opening-balances", status_code=201)
async def post_opening_balances(
    client_id: str,
    req: OpeningBalancesRequest,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    result = await db.execute(select(Client).filter(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")
    tid = tenant_filter(user)
    if tid and client.tenant_id != tid:
        raise HTTPException(403, "Access denied")
    if client.opening_balances_posted_at:
        raise HTTPException(
            409,
            "Opening balances were already posted on "
            f"{client.opening_balances_posted_at:%d-%b-%Y}. They are not posted twice.",
        )

    debits = sum((l.amount for l in req.lines if l.type == "debit"), Decimal("0"))
    credits = sum((l.amount for l in req.lines if l.type == "credit"), Decimal("0"))
    if debits != credits:
        raise HTTPException(400, f"Opening balances do not balance: debits {debits} vs credits {credits}")

    company = client.tally_company or client.name
    await _ensure_opening_ledgers(client, company, req.lines)

    entries = [
        {"ledger_name": l.ledger, "is_debit": l.type == "debit", "amount": float(l.amount)}
        for l in req.lines
    ]
    xml = _build_voucher_xml(
        company=company, voucher_type="journal", date=req.books_begin,
        narration=req.narration, entries=entries, stock_items=[],
        invoice_subtype="accounting_invoice", reference="", master_id="", dispatch=None,
    )
    remote_id = str(uuid.uuid4())
    from app.api.v1.vouchers import _retag_voucher, _verify_tally_voucher
    xml = _retag_voucher(xml, remote_id, False)
    try:
        resp = await route_tally_xml(client, xml)
    except ConnectionError:
        raise HTTPException(503, "Tally PC is offline. Opening balances were not posted.")
    if "LINEERROR" in resp or "IMPORTERROR" in resp:
        raise HTTPException(422, "Tally rejected the opening journal: " + _tally_error(resp))
    try:
        created = ET.fromstring(resp).find(".//CREATED")
        n_created = int(created.text) if created is not None and created.text else 0
    except ET.ParseError:
        n_created = 0
    if n_created != 1:
        raise HTTPException(422, "Tally did not create the opening journal. Response: " + resp[:500])

    client.opening_balances_posted_at = datetime.utcnow()
    client.opening_balances_remote_id = remote_id
    verification = await _verify_tally_voucher(
        client, company, remote_id, req.books_begin, entries=entries, narration=req.narration,
    )
    client.opening_balances_verification = verification
    client.opening_balances_verified_at = datetime.utcnow() if verification.get("verified") else None
    await db.commit()
    return {
        "status": "posted",
        "company": company,
        "books_begin": req.books_begin.isoformat(),
        "total": float(debits),
        "verified": bool(verification.get("verified")),
        "verification": verification,
    }
