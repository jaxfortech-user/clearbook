"""Client-scoped party onboarding, atomic CSV imports and verified master sync."""
import csv
import io
import re
from datetime import datetime
from typing import Literal
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.tally_routing import route_tally_xml
from app.models.client import Client
from app.models.party import Party
from app.services.audit_service import log

router = APIRouter(dependencies=[Depends(get_current_user)])


class PartyInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=255)
    kind: Literal["customer", "supplier"]
    address: str = Field(min_length=1, max_length=2000)
    city: str = Field(min_length=1, max_length=100)
    country: str = Field(default="United Arab Emirates", min_length=1, max_length=100)
    trn: str | None = Field(default=None, pattern=r"^[0-9]{15}$")
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=50)
    maintain_billwise: bool = True
    credit_days: int = Field(default=0, ge=0, le=3650)

    @model_validator(mode="after")
    def valid_email(self):
        if self.email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.email):
            raise ValueError("Email address is invalid")
        if any(ord(c) < 32 and c not in "\n\r\t" for value in self.model_dump().values() if isinstance(value, str) for c in value):
            raise ValueError("Unsupported control character")
        return self


class PartyEdit(PartyInput):
    version: int = Field(ge=1)


class ImportRows(BaseModel):
    rows: list[PartyInput] = Field(min_length=1, max_length=1000)


async def client_for(db, user, client_id):
    q = select(Client).where(Client.id == client_id)
    if user.role != "super_admin":
        q = q.where(Client.tenant_id == user.tenant_id)
    client = (await db.execute(q)).scalar_one_or_none()
    if not client:
        raise HTTPException(404, "Client not found")
    return client


def output(p):
    fields = list(PartyInput.model_fields) + ["id", "version", "sync_status", "synced_company"]
    return {**{k: getattr(p, k) for k in fields}, "synced_at": p.synced_at.isoformat() if p.synced_at else None}


async def ensure_unique(db, client_id, rows, exclude=None):
    keys = [" ".join(r.name.casefold().split()) for r in rows]
    if len(set(keys)) != len(keys):
        raise HTTPException(409, "The file contains duplicate party names")
    q = select(Party).where(Party.client_id == client_id, Party.name_key.in_(keys))
    if exclude:
        q = q.where(Party.id != exclude)
    if (await db.execute(q)).scalars().first():
        raise HTTPException(409, "A party with this name already exists for this client; edit it instead")


@router.get("/{client_id}")
async def list_parties(client_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    await client_for(db, user, client_id)
    rows = (await db.execute(select(Party).where(Party.client_id == client_id).order_by(Party.name))).scalars().all()
    return [output(p) for p in rows]


@router.post("/{client_id}/import-preview")
async def preview(client_id: str, file: UploadFile = File(...), db=Depends(get_db), user=Depends(get_current_user)):
    await client_for(db, user, client_id)
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(422, "Use the UTF-8 CSV template")
    data = await file.read(2_000_001)
    if len(data) > 2_000_000:
        raise HTTPException(413, "Maximum import size is 2 MB")
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("Missing or duplicate column headings")
        rows, errors = [], []
        for index, raw in enumerate(reader, 2):
            if index > 1001:
                raise ValueError("Maximum 1,000 rows per import")
            try:
                cleaned = {k: v for k, v in raw.items() if v not in (None, "")}
                rows.append(PartyInput.model_validate(cleaned))
            except Exception as exc:
                errors.append({"row": index, "error": str(exc)})
        if not rows and not errors:
            raise ValueError("The file contains no party rows")
        if not errors:
            await ensure_unique(db, client_id, rows)
        return {"rows": [r.model_dump() for r in rows], "errors": errors, "can_import": not errors}
    except HTTPException:
        raise
    except (ValueError, UnicodeError, csv.Error) as exc:
        raise HTTPException(422, str(exc))


@router.post("/{client_id}/import")
async def commit_import(client_id: str, body: ImportRows, db=Depends(get_db), user=Depends(get_current_user)):
    client = await client_for(db, user, client_id)
    await ensure_unique(db, client_id, body.rows)
    result = []
    for row in body.rows:
        p = Party(client_id=client_id, tenant_id=client.tenant_id, name_key=" ".join(row.name.casefold().split()), **row.model_dump())
        db.add(p)
        result.append(p)
    try:
        await db.flush()
        for p in result:
            await log(db, "party", p.id, "party_created", client_id=client_id, tenant_id=client.tenant_id, actor=user.email, details={"name": p.name, "source": "manual_or_csv"})
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "A simultaneous import created a duplicate. No rows were imported")
    return [output(p) for p in result]


@router.put("/{client_id}/{party_id}")
async def edit(client_id: str, party_id: str, body: PartyEdit, db=Depends(get_db), user=Depends(get_current_user)):
    client = await client_for(db, user, client_id)
    p = (await db.execute(select(Party).where(Party.id == party_id, Party.client_id == client_id).with_for_update())).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Party not found")
    if p.version != body.version:
        raise HTTPException(409, "This party was changed by another user. Reload before editing")
    if p.synced_at and p.name != body.name:
        raise HTTPException(409, "Renaming a synchronized party requires a controlled Tally ledger migration")
    await ensure_unique(db, client_id, [body], exclude=p.id)
    before = output(p)
    for k, value in body.model_dump(exclude={"version"}).items():
        setattr(p, k, value)
    p.name_key = " ".join(p.name.casefold().split())
    p.version += 1
    p.sync_status = "pending"
    p.updated_at = datetime.utcnow()
    await log(db, "party", p.id, "party_updated", client_id=client_id, tenant_id=client.tenant_id, actor=user.email, details={"before": before, "after": output(p)})
    await db.commit()
    return output(p)


def read_xml(company, name):
    return f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Object</TYPE><SUBTYPE>Ledger</SUBTYPE><ID TYPE="Name">{escape(name)}</ID></HEADER><BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><FETCHLIST><FETCH>Name</FETCH><FETCH>Parent</FETCH><FETCH>Address</FETCH><FETCH>CountryOfResidence</FETCH><FETCH>VATRegistrationNumber</FETCH><FETCH>IsBillWiseOn</FETCH><FETCH>BillCreditPeriod</FETCH><FETCH>Email</FETCH><FETCH>LedgerPhone</FETCH></FETCHLIST></DESC></BODY></ENVELOPE>'


def party_xml(p, company, action):
    group = "Sundry Debtors" if p.kind == "customer" else "Sundry Creditors"
    addresses = "".join(f"<ADDRESS>{escape(line)}</ADDRESS>" for line in (p.address.splitlines() + [p.city]))
    return f'<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA><TALLYMESSAGE><LEDGER NAME={quoteattr(p.name)} ACTION="{action}"><NAME>{escape(p.name)}</NAME><PARENT>{group}</PARENT><ADDRESS.LIST TYPE="String">{addresses}</ADDRESS.LIST><COUNTRYOFRESIDENCE>{escape(p.country)}</COUNTRYOFRESIDENCE><VATREGISTRATIONNUMBER>{escape(p.trn or "")}</VATREGISTRATIONNUMBER><EMAIL>{escape(p.email or "")}</EMAIL><LEDGERPHONE>{escape(p.phone or "")}</LEDGERPHONE><ISBILLWISEON>{"Yes" if p.maintain_billwise else "No"}</ISBILLWISEON><BILLCREDITPERIOD>{p.credit_days} Days</BILLCREDITPERIOD></LEDGER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>'


@router.post("/{client_id}/{party_id}/sync")
async def sync(client_id: str, party_id: str, replace_existing: bool = False, db=Depends(get_db), user=Depends(get_current_user)):
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "A CA admin must synchronize party masters")
    client = await client_for(db, user, client_id)
    if not client.tally_company:
        raise HTTPException(409, "Configure the client's Tally company first")
    p = (await db.execute(select(Party).where(Party.id == party_id, Party.client_id == client_id).with_for_update())).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Party not found")
    try:
        raw = await route_tally_xml(client, read_xml(client.tally_company, p.name))
        root = ET.fromstring(raw)
        existing = next((e for e in root.iter("LEDGER") if (e.get("NAME") or e.findtext("NAME")) == p.name), None)
        if existing is not None and (not p.synced_at or p.synced_company != client.tally_company) and not replace_existing:
            raise HTTPException(409, "An existing Tally ledger needs explicit review. Select 'Update existing Tally ledger' to synchronize its details")
        reply = ET.fromstring(await route_tally_xml(client, party_xml(p, client.tally_company, "Alter" if existing is not None else "Create")))
        if reply.findtext(".//LINEERROR") or sum(int(reply.findtext(f".//{tag}") or 0) for tag in ("CREATED", "ALTERED")) != 1:
            raise ValueError("Tally did not confirm exactly one master update")
        verified = ET.fromstring(await route_tally_xml(client, read_xml(client.tally_company, p.name)))
        ledger = next((e for e in verified.iter("LEDGER") if (e.get("NAME") or e.findtext("NAME")) == p.name), None)
        expected_group = "Sundry Debtors" if p.kind == "customer" else "Sundry Creditors"
        if ledger is None or ledger.findtext("PARENT") != expected_group or (ledger.findtext("VATREGISTRATIONNUMBER") or "") != (p.trn or "") or (ledger.findtext("ISBILLWISEON") or "").lower() != ("yes" if p.maintain_billwise else "no"):
            raise ValueError("Tally read-back did not confirm party group, TRN and bill-wise settings")
        if [e.text or "" for e in ledger.findall(".//ADDRESS")] != p.address.splitlines() + [p.city] or ledger.findtext("COUNTRYOFRESIDENCE") != p.country:
            raise ValueError("Tally read-back did not confirm the full party address and country")
        credit = ledger.findtext("BILLCREDITPERIOD") or ""
        if int((re.search(r"\d+", credit).group() if re.search(r"\d+", credit) else "0")) != p.credit_days:
            raise ValueError("Tally read-back did not confirm the credit period")
        if (ledger.findtext("EMAIL") or "") != (p.email or "") or (ledger.findtext("LEDGERPHONE") or "") != (p.phone or ""):
            raise ValueError("Tally read-back did not confirm the party contact details")
        p.sync_status = "verified"
        p.synced_at = datetime.utcnow()
        p.synced_company = client.tally_company
        error = None
    except HTTPException:
        raise
    except Exception:
        p.sync_status = "verification_required"
        error = "Synchronization is not verified. Check the live Tally master before retrying; an update may have reached Tally"
    await log(db, "party", p.id, "party_sync_result", client_id=client_id, tenant_id=client.tenant_id, actor=user.email, details={"status": p.sync_status, "company": client.tally_company})
    await db.commit()
    if error:
        raise HTTPException(503, error)
    return output(p)
