"""Client-scoped party onboarding, atomic CSV imports and verified master sync."""
import csv
import io
import re
import hashlib
import json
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
from app.models.document import Document
from app.services.audit_service import log
from app.services.party_resolution import resolve_side, reviewed_identity
from app.services.linked_tally import xml_root, num, TallyGateway
from app.services.opening_plan import bill_signature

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
        from app.services.party_resolution import looks_like_address
        if looks_like_address(self.name):
            raise ValueError("Enter the legal party name separately from the address")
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
    fields = list(PartyInput.model_fields) + ["id", "version", "sync_status", "synced_company", "source_document_id"]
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


class DocumentPartyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    reviewed: Literal[True]
    party: PartyInput


def document_party_draft(doc, client):
    """Choose a counterparty only from the explicitly reviewed document side."""
    sides = {"our_sales_invoice": ("buyer", "customer"), "our_credit_note": ("buyer", "customer"),
             "our_receipt_voucher": ("buyer", "customer"), "supplier_invoice": ("vendor", "supplier"),
             "supplier_credit_note": ("vendor", "supplier"), "our_payment_voucher": ("vendor", "supplier"),
             "cash_payment_voucher": ("vendor", "supplier")}
    if doc.declared_side not in sides:
        raise HTTPException(422, "First select the document side. Only customer/supplier documents can create party masters")
    prefix, kind = sides[doc.declared_side]
    data = doc.extracted_data or {}
    # For tax invoices, never trust the model's buyer/vendor labels as the
    # source of party identity. Resolve the roles from the document text using
    # this client's TRN, the same control used by voucher preparation.
    invoice_sides = {"our_sales_invoice": "issuer", "supplier_invoice": "buyer",
                     "our_credit_note": "issuer", "supplier_credit_note": "buyer"}
    if doc.declared_side in invoice_sides:
        our_trn = getattr(client, "trn", None)
        if not our_trn:
            raise HTTPException(422, "Set this client's TRN before reviewing a party from an invoice")
        resolved = reviewed_identity(doc, resolve_side(data.get("source_text") or "", our_trn))
        expected_role = invoice_sides[doc.declared_side]
        if resolved.get("role") != expected_role:
            raise HTTPException(422, "Invoice party roles could not be verified against this client's TRN. Check the document type, source text and client TRN before creating a party")
        counterparty = (resolved.get("counterparty_name") or "").strip()
        if not counterparty:
            raise HTTPException(422, "The invoice text does not identify the counterparty. A party master cannot be proposed from this document")
        data = dict(data)
        counter_prefix = "buyer" if expected_role == "issuer" else "vendor"
        for field in ("name", "trn", "address", "city", "country", "email", "phone"):
            resolved_value = resolved.get("counterparty_" + field)
            if field == "name":
                resolved_value = counterparty
            if field in ('address', 'city', 'country') and f'{counter_prefix}_{field}' in (getattr(doc, 'corrections', None) or {}):
                continue
            if resolved_value:
                data[counter_prefix + "_" + field] = resolved_value
    snapshot = {"document_id": doc.id, "client_id": doc.client_id, "side": doc.declared_side, "data": data}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    draft = {field: str(data.get(f"{prefix}_{field}") or "").strip() for field in ("name", "address", "city", "country", "trn", "email", "phone")}
    own_names = {" ".join(str(n or "").casefold().split()) for n in (client.name, client.tally_company)} - {""}
    if " ".join(draft["name"].casefold().split()) in own_names:
        draft = {k: "" for k in draft}
    from app.services.payment_terms import credit_days
    draft.update(kind=kind, maintain_billwise=True, credit_days=credit_days(data)
                 if doc.declared_side in ("our_sales_invoice", "supplier_invoice") else 0)
    return {"draft": draft, "source_hash": digest, "source_document_id": doc.id,
            "missing_fields": [k for k in ("name", "address", "city", "country") if not draft[k]]}


async def document_for_party(db, user, client_id, document_id, *, lock=False):
    client = await client_for(db, user, client_id)
    query = select(Document).where(Document.id == document_id, Document.client_id == client.id,
                                   Document.tenant_id == client.tenant_id)
    if lock:
        query = query.with_for_update()
    doc = (await db.execute(query)).scalar_one_or_none()
    if not doc or doc.status == "archived":
        raise HTTPException(404, "Document not found")
    if doc.status not in ("extracted", "needs_review", "verified", "voucher_created", "approved"):
        raise HTTPException(409, "Wait for document extraction to finish before reviewing its party")
    return client, doc


@router.get("/{client_id}/from-document/{document_id}")
async def preview_document_party(client_id: str, document_id: str, db=Depends(get_db), user=Depends(get_current_user)):
    client, doc = await document_for_party(db, user, client_id, document_id)
    result = document_party_draft(doc, client)
    key = " ".join(result["draft"]["name"].casefold().split())
    existing = (await db.execute(select(Party).where(Party.client_id == client.id,
                (Party.source_document_id == doc.id) | (Party.name_key == key)))).scalars().all()
    result["existing_parties"] = [output(p) for p in existing]
    return result


@router.post("/{client_id}/from-document/{document_id}")
async def create_document_party(client_id: str, document_id: str, body: DocumentPartyCreate,
                                db=Depends(get_db), user=Depends(get_current_user)):
    client, doc = await document_for_party(db, user, client_id, document_id, lock=True)
    source = document_party_draft(doc, client)
    if body.expected_source_hash != source["source_hash"]:
        raise HTTPException(409, "The document changed after review. Reload its party details and review again")
    if body.party.kind != source["draft"]["kind"]:
        raise HTTPException(422, "Party type must agree with the reviewed document side")
    name_key = " ".join(body.party.name.casefold().split())
    own_names = {" ".join(str(n or "").casefold().split()) for n in (client.name, client.tally_company)}
    if name_key in own_names or (body.party.trn and body.party.trn == getattr(client, "trn", None)):
        raise HTTPException(422, "The party must be the counterparty, not this client")
    existing = (await db.execute(select(Party).where(Party.source_document_id == doc.id))).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "A party has already been created from this document. Review it in Customers & Suppliers")
    await ensure_unique(db, client.id, [body.party])
    p = Party(client_id=client.id, tenant_id=client.tenant_id, name_key=name_key,
              source_document_id=doc.id, source_data_hash=source["source_hash"], **body.party.model_dump())
    db.add(p)
    try:
        await db.flush()
        await log(db, "party", p.id, "document_party_reviewed", client_id=client.id, tenant_id=client.tenant_id,
                  actor=user.email, details={"source_document_id": doc.id, "source_hash": source["source_hash"],
                                            "extracted_draft": source["draft"], "reviewed_fields": body.party.model_dump()})
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "This party or document was saved in another session. Reload before continuing")
    return output(p)


@router.post("/{client_id}/import-preview")
async def preview(client_id: str, file: UploadFile = File(...), db=Depends(get_db), user=Depends(get_current_user)):
    await client_for(db, user, client_id)
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(422, "Use the UTF-8 CSV template")
    data = await file.read(2_000_001)
    if len(data) > 2_000_000:
        raise HTTPException(413, "Maximum import size is 2 MB")
    result = parse_party_csv(data)
    if result["can_import"]:
        await ensure_unique(db, client_id, [PartyInput.model_validate(r) for r in result["rows"]])
    return result


def parse_party_csv(data: bytes):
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
    return f'<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Object</TYPE><SUBTYPE>Ledger</SUBTYPE><ID TYPE="Name">{escape(name)}</ID></HEADER><BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><FETCHLIST><FETCH>Name</FETCH><FETCH>Parent</FETCH><FETCH>Address.*</FETCH><FETCH>LedMailingDetails.*</FETCH><FETCH>StateName</FETCH><FETCH>CountryOfResidence</FETCH><FETCH>VATTINNumber</FETCH><FETCH>OpeningBalance</FETCH><FETCH>ClosingBalance</FETCH><FETCH>BillAllocations.*</FETCH><FETCH>IsBillWiseOn</FETCH><FETCH>BillCreditPeriod</FETCH><FETCH>Email</FETCH><FETCH>LedgerPhone</FETCH></FETCHLIST></DESC></BODY></ENVELOPE>'


def party_xml(p, company, action, effective_from=None):
    group = "Sundry Debtors" if p.kind == "customer" else "Sundry Creditors"
    addresses = "".join(f"<ADDRESS>{escape(line)}</ADDRESS>" for line in (p.address.splitlines() + [p.city]))
    mailing = ""
    if effective_from:
        mailing = (f'<LEDMAILINGDETAILS.LIST><APPLICABLEFROM>{effective_from}</APPLICABLEFROM>'
            f'<MAILINGNAME>{escape(p.name)}</MAILINGNAME><STATE>{escape(p.city)}</STATE>'
            f'<COUNTRY>{escape(p.country)}</COUNTRY><ADDRESS.LIST TYPE="String">{addresses}</ADDRESS.LIST>'
            '</LEDMAILINGDETAILS.LIST>')
    return f'<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA><TALLYMESSAGE><LEDGER NAME={quoteattr(p.name)} ACTION="{action}"><NAME>{escape(p.name)}</NAME><PARENT>{group}</PARENT><ADDRESS.LIST TYPE="String">{addresses}</ADDRESS.LIST><COUNTRYOFRESIDENCE>{escape(p.country)}</COUNTRYOFRESIDENCE><VATTINNUMBER>{escape(p.trn or "")}</VATTINNUMBER><EMAIL>{escape(p.email or "")}</EMAIL><LEDGERPHONE>{escape(p.phone or "")}</LEDGERPHONE><ISBILLWISEON>{"Yes" if p.maintain_billwise else "No"}</ISBILLWISEON><BILLCREDITPERIOD>{p.credit_days} Days</BILLCREDITPERIOD>{mailing}</LEDGER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>'


def party_master_hash(ledger):
    """Fence an automatic enrichment against changes since its first read."""
    if ledger is None:
        return None
    fields = ['PARENT', 'VATTINNUMBER', 'ISBILLWISEON', 'BILLCREDITPERIOD',
              'EMAIL', 'LEDGERPHONE', 'COUNTRYOFRESIDENCE', 'STATENAME']
    data = {field: ledger.findtext(field) or '' for field in fields}
    data['name'] = ledger.get('NAME') or ledger.findtext('NAME')
    data['address'] = [node.text or '' for node in ledger.findall('ADDRESS.LIST/ADDRESS')]
    data['mailing'] = [ET.tostring(node, encoding='unicode') for node in ledger.findall('LEDMAILINGDETAILS.LIST')]
    data['opening'] = str(num(ledger.findtext('OPENINGBALANCE') or '0'))
    data['closing'] = str(num(ledger.findtext('CLOSINGBALANCE') or '0'))
    data['bills'] = sorted(bill_signature(ledger).items(), key=lambda item: repr(item[0]))
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


@router.post("/{client_id}/{party_id}/sync")
async def sync(client_id: str, party_id: str, replace_existing: bool = False, db=Depends(get_db), user=Depends(get_current_user), *, create_only: bool = False, expected_existing_hash: str | None = None, expected_party_version: int | None = None):
    return await sync_party(client_id, party_id, replace_existing, db, user, create_only=create_only,
                            expected_existing_hash=expected_existing_hash, expected_party_version=expected_party_version)


async def sync_party(client_id, party_id, replace_existing, db, user, *, create_only=False,
                     expected_existing_hash=None, expected_party_version=None, setup_guid=None, verify_only=False):
    if user.role not in ("ca_admin", "super_admin"):
        raise HTTPException(403, "A CA admin must synchronize party masters")
    client = await client_for(db, user, client_id)
    if not client.tally_company:
        raise HTTPException(409, "Configure the client's Tally company first")
    p = (await db.execute(select(Party).where(Party.id == party_id, Party.client_id == client_id).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Party not found")
    if expected_party_version is not None and p.version != expected_party_version:
        raise HTTPException(409, 'The saved party changed after review; no Tally master update was sent')
    phase = "reading the existing Tally ledger"
    try:
        from datetime import date
        gateway = TallyGateway(client, client.tally_company, date.today(), date.today())
        names = await gateway.collection('PartySyncNames', 'Ledger', ['Name', 'VATTINNUMBER'])
        if p.trn and any((node.findtext('VATTINNUMBER') or '').strip() == p.trn and
                         (node.get('NAME') or node.findtext('NAME') or '').casefold().strip() != p.name.casefold().strip()
                         for node in names):
            raise HTTPException(409, 'This TRN is already assigned to another Tally name. Resolve the duplicate before sync.')
        found = any((node.get('NAME') or node.findtext('NAME') or '').casefold().strip() == p.name.casefold().strip() for node in names)
        root = xml_root(await route_tally_xml(client, read_xml(client.tally_company, p.name))) if found else ET.Element('ENVELOPE')
        existing = next((e for e in root.iter("LEDGER") if (e.get("NAME") or e.findtext("NAME")) == p.name), None)
        if found and existing is None:
            raise ValueError('Tally listed this party but did not return its details; no master update was sent')
        if verify_only and existing is None:
            raise HTTPException(409, f"{p.name} is no longer in Tally. Review both files again.")
        if expected_existing_hash and party_master_hash(existing) != expected_existing_hash:
            raise HTTPException(409, 'The Tally party changed during automatic setup. Recheck the saved plan; no master update was sent')
        if existing is not None and create_only:
            raise HTTPException(409, 'A Tally master appeared during automatic creation. Recheck the invoice plan to verify it; no existing master was changed')
        if not setup_guid and existing is not None and (not p.synced_at or p.synced_company != client.tally_company) and not replace_existing:
            raise HTTPException(409, "An existing Tally ledger needs explicit review. Select 'Update existing Tally ledger' to synchronize its details")
        # Bind mailing details to the company's opening date, not the server's
        # current date, so historical test-period documents use the reviewed address.
        phase = "checking company identity and mailing date"
        company = await TallyGateway(client, client.tally_company, date.today(), date.today()).object(
            "Company", client.tally_company, ["Name", "GUID", "BooksFrom"])
        bound_guid = (client.tally_setup or {}).get("company_guid")
        if not bound_guid or company.findtext("GUID") != bound_guid or (setup_guid and bound_guid != setup_guid):
            raise ValueError("The connected company identity is not the verified company")
        effective_from = company.findtext("BOOKSFROM") or ""
        if not re.fullmatch(r"[0-9]{8}", effective_from):
            raise ValueError("The company books-beginning date could not be verified")
        before_opening = (num(existing.findtext("OPENINGBALANCE") or "0"), bill_signature(existing)) if existing is not None else None
        before_closing = num(existing.findtext('CLOSINGBALANCE') or '0') if existing is not None else None
        if setup_guid and existing is not None:
            # A retry may follow a lost write response. Never alter an existing master.
            phase = "checking the existing master against approved details"
            ledger = existing
        else:
            phase = "updating reviewed supplier details"
            reply = xml_root(await route_tally_xml(client, party_xml(p, client.tally_company, "Alter" if existing is not None else "Create", effective_from)))
            if reply.findtext(".//LINEERROR") or sum(int(reply.findtext(f".//{tag}") or 0) for tag in ("CREATED", "ALTERED")) != 1:
                raise ValueError("Tally did not confirm exactly one master update")
            phase = "verifying updated supplier details"
            verified = xml_root(await route_tally_xml(client, read_xml(client.tally_company, p.name)))
            ledger = next((e for e in verified.iter("LEDGER") if (e.get("NAME") or e.findtext("NAME")) == p.name), None)
        expected_group = "Sundry Debtors" if p.kind == "customer" else "Sundry Creditors"
        if ledger is None or ledger.findtext("PARENT") != expected_group or (ledger.findtext("VATTINNUMBER") or "") != (p.trn or "") or (ledger.findtext("ISBILLWISEON") or "").lower() != ("yes" if p.maintain_billwise else "no"):
            raise ValueError("Tally read-back did not confirm party group, TRN and bill-wise settings")
        mailing = next((entry for entry in ledger.findall("LEDMAILINGDETAILS.LIST")
            if entry.findtext("APPLICABLEFROM") == effective_from), None)
        address_node = mailing if mailing is not None else ledger
        country = mailing.findtext("COUNTRY") if mailing is not None else ledger.findtext("COUNTRYOFRESIDENCE")
        if [e.text or "" for e in address_node.findall("ADDRESS.LIST/ADDRESS")] != p.address.splitlines() + [p.city] or country != p.country:
            raise ValueError("Tally read-back did not confirm the full party address and country")
        credit = ledger.findtext("BILLCREDITPERIOD") or ""
        if int((re.search(r"\d+", credit).group() if re.search(r"\d+", credit) else "0")) != p.credit_days:
            raise ValueError("Tally read-back did not confirm the credit period")
        if (ledger.findtext("EMAIL") or "") != (p.email or "") or (ledger.findtext("LEDGERPHONE") or "") != (p.phone or ""):
            raise ValueError("Tally read-back did not confirm the party contact details")
        if before_opening is not None and (num(ledger.findtext("OPENINGBALANCE") or "0"), bill_signature(ledger)) != before_opening:
            raise ValueError("Opening balance or bill allocations changed; reconcile in Tally before continuing")
        if before_closing is not None and num(ledger.findtext('CLOSINGBALANCE') or '0') != before_closing:
            raise ValueError('Ledger closing balance changed; reconcile in Tally before continuing')
        p.sync_status = "verified"
        p.synced_at = datetime.utcnow()
        p.synced_company = client.tally_company
        error = None
    except HTTPException:
        raise
    except Exception as exc:
        p.sync_status = "verification_required"
        error = f"Synchronization is not verified while {phase}: {str(exc)[:350]}. Check the live Tally master before retrying; an update may have reached Tally"
    await log(db, "party", p.id, "party_sync_result", client_id=client_id, tenant_id=client.tenant_id, actor=user.email, details={"status": p.sync_status, "company": client.tally_company})
    await db.commit()
    if error:
        raise HTTPException(503, error)
    return output(p)
