"""Prepare invoice parties without a separate manual master-onboarding trip.

Readiness may adopt a matching live master, but never writes to Tally. Only an
approved posting request can create a missing master or complete blank details
from its source. Populated conflicting fields always require review.
"""
import re
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import select
from app.models.document import Document
from app.models.party import Party
from app.services.linked_tally import TallyGateway, company_post_lock, inventory_key, xml_root
from app.services.audit_service import log
from app.core.tally_routing import route_tally_xml
from app.services.party_resolution import _labelled_blocks


class PartyGroupConflict(ValueError):
    pass


def issue(message):
    return {"code": "party_unverified", "message": message}


def source_details_match(doc, draft):
    """Never auto-create an address taken from the other side of an invoice."""
    def words(value):
        return ' '.join(re.findall(r'\w+', str(value or '').casefold()))
    blocks = [block for block in _labelled_blocks((doc.extracted_data.get('source_text') or '').splitlines())
              if block['trn'] == draft['trn'] and inventory_key(block['name']) == inventory_key(draft['name'])]
    from app.services.party_resolution import _letterhead
    head = _letterhead((doc.extracted_data.get("source_text") or "").splitlines())
    if head and head["trn"] == draft["trn"] and inventory_key(head["name"]) == inventory_key(draft["name"]):
        blocks.append(head)
    return any(all(words(draft[field]) and words(draft[field]) in words(block['text'])
                   for field in ('address', 'city', 'country')) for block in blocks)


def matching_master(root, name, kind, trn, *, allow_blank_trn=False):
    matches = [node for node in root.iter('LEDGER')
               if inventory_key(node.get('NAME') or node.findtext('NAME')) == inventory_key(name)]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError('Multiple Tally masters match the invoice party; review Customers & Suppliers')
    ledger = matches[0]
    group = 'Sundry Creditors' if kind == 'supplier' else 'Sundry Debtors'
    actual_group = ledger.findtext('PARENT') or ''
    actual_trn = (ledger.findtext('VATTINNUMBER') or '').strip()
    if actual_group != group:
        raise PartyGroupConflict(f"The Tally party group '{actual_group or 'blank'}' conflicts with the invoice's expected '{group}'. Review the proposed correction")
    if actual_trn != trn and not (allow_blank_trn and not actual_trn):
        raise ValueError(f"The Tally party TRN '{actual_trn or 'blank'}' conflicts with invoice TRN '{trn}'. Review Customers & Suppliers")
    if (ledger.findtext('ISBILLWISEON') or '').lower() != 'yes':
        raise ValueError('Enable and review bill-wise tracking for the existing Tally party in Customers & Suppliers')
    return ledger


def live_details(ledger, draft, voucher_date):
    """Use live mailing details when present; never invent an address or city."""
    as_of = voucher_date.strftime('%Y%m%d')
    dated = [row for row in ledger.findall('LEDMAILINGDETAILS.LIST')
             if re.fullmatch(r'\d{8}', row.findtext('APPLICABLEFROM') or '')
             and row.findtext('APPLICABLEFROM') <= as_of]
    mailing = max(dated, key=lambda row: row.findtext('APPLICABLEFROM')) if dated else ledger
    lines = [row.text or '' for row in mailing.findall('ADDRESS.LIST/ADDRESS')]
    city = mailing.findtext('STATE') or ledger.findtext('STATENAME') or draft['city']
    if len(lines) > 1 and inventory_key(lines[-1]) == inventory_key(city):
        lines.pop()
    address = '\n'.join(lines).strip()
    credit = ledger.findtext('BILLCREDITPERIOD') or ''
    credit_days = int(re.search(r'\d+', credit).group()) if re.search(r'\d+', credit) else 0
    return {**draft,
        'address': address or draft['address'],
        'city': city,
        'country': mailing.findtext('COUNTRY') or ledger.findtext('COUNTRYOFRESIDENCE') or draft['country'],
        'email': ledger.findtext('EMAIL') or None,
        'phone': ledger.findtext('LEDGERPHONE') or None,
        'maintain_billwise': True, 'credit_days': credit_days}


async def ensure_invoice_party(db, client, voucher, *, allow_create=False, preflight=False, actor='system'):
    """Return a review blocker, or None when verified/preparable at posting."""
    if (voucher.voucher_type or '').lower() not in ('sales', 'purchase'):
        return None
    if allow_create and voucher.status not in ('approved', 'queued_for_tally'):
        return issue('Approve this invoice before automatic party creation')
    from app.api.v1.parties import document_party_draft, PartyInput, read_xml, sync, party_master_hash
    from types import SimpleNamespace

    key = inventory_key(voucher.party_name)
    party = (await db.execute(select(Party).where(Party.client_id == client.id,
        Party.tenant_id == client.tenant_id, Party.name_key == key).with_for_update())).scalar_one_or_none()
    kind = 'supplier' if voucher.voucher_type.lower() == 'purchase' else 'customer'
    cached_verified = party and party.kind == kind and party.sync_status == 'verified' and party.synced_company == client.tally_company
    doc = (await db.execute(select(Document).where(Document.id == voucher.document_id,
        Document.client_id == client.id, Document.tenant_id == client.tenant_id))).scalar_one_or_none() if voucher.document_id else None
    if not doc:
        if cached_verified:
            return None
        return issue('Review and verify this invoice party in Customers & Suppliers; a source invoice is required for automatic setup')
    try:
        source = document_party_draft(doc, client)
        draft = source['draft']
        if cached_verified and inventory_key(draft['name']) == key and draft['kind'] == kind and (draft['trn'] or '') == (party.trn or ''):
            return None
        if inventory_key(draft['name']) != key or draft['kind'] != kind or not re.fullmatch(r'\d{15}', draft['trn']):
            return issue('Invoice party name, type or TRN needs review before automatic setup')
        if party and (party.kind != kind or party.trn != draft['trn']):
            return issue('The saved party type or TRN conflicts with the invoice. Review Customers & Suppliers')
        async with company_post_lock(client, client.tally_company):
            gateway = TallyGateway(client, client.tally_company, voucher.voucher_date, voucher.voucher_date)
            company = await gateway.object('Company', client.tally_company, ['Name', 'GUID', 'BooksFrom'])
            bound = (client.tally_setup or {}).get('company_guid')
            if not bound or company.findtext('GUID') != bound:
                return issue('The connected Tally company identity must be verified before automatic party setup')
            names = await gateway.collection('InvoicePartyNames', 'Ledger', ['Name', 'VATTINNumber'])
            named = [node for node in names if inventory_key(node.get('NAME') or node.findtext('NAME')) == key]
            if len(named) > 1:
                return issue('Multiple Tally masters match this invoice party; review Customers & Suppliers')
            if not named and any((node.findtext('VATTINNUMBER') or '').strip() == draft['trn'] for node in names):
                return issue('This TRN already belongs to another Tally ledger name. Review Customers & Suppliers before creating a duplicate')
            root = xml_root(await route_tally_xml(client, read_xml(client.tally_company, draft['name']))) if named else xml_root('<ENVELOPE/>')
            ledger = matching_master(root, draft['name'], kind, draft['trn'], allow_blank_trn=True)
            if named and ledger is None:
                return issue('Tally listed this party but did not return its details. Nothing was created; retry verification')
            if ledger is not None:
                details = live_details(ledger, draft, voucher.voucher_date)
            else:
                if not source_details_match(doc, draft):
                    return issue('Confirm the party address, city and country against its invoice block before automatic creation')
                details = draft
            enrich = ledger is not None and not (ledger.findtext('VATTINNUMBER') or '').strip()
            if enrich:
                if not source_details_match(doc, draft):
                    return issue('Confirm the party address, city and country against its invoice block before filling blank Tally details')
                # live_details keeps each populated live value. If it disagrees
                # with the source, do not silently bind this TRN to that master.
                if any(inventory_key(details[field]) != inventory_key(draft[field]) for field in ('address', 'city', 'country')):
                    return issue('Existing Tally mailing details conflict with the invoice. Review Customers & Suppliers before filling its blank TRN')
            validated = PartyInput.model_validate(details)
            if party is not None and ledger is not None:
                differing = [field for field in ('address', 'city', 'country', 'email', 'phone')
                    if inventory_key(getattr(party, field, None)) != inventory_key(details.get(field))]
                if differing or party.maintain_billwise is not True or party.credit_days != details['credit_days']:
                    return issue('The saved party details differ from Tally. Review Customers & Suppliers; no existing master was changed')
            if (ledger is None or enrich) and not allow_create:
                # No Tally mutation in a readiness check. The approved posting
                # request repeats these checks before creating this master.
                return None if preflight else issue('A CA admin must post this approved invoice to prepare and verify its party automatically')
            if party is None:
                party = Party(client_id=client.id, tenant_id=client.tenant_id, name_key=key,
                    source_document_id=doc.id, source_data_hash=source['source_hash'],
                    **validated.model_dump())
                db.add(party)
                await db.flush()
            if ledger is not None and not enrich:
                party.sync_status = 'verified'
                party.synced_at = datetime.utcnow()
                party.synced_company = client.tally_company
                await log(db, 'party', party.id, 'invoice_party_auto_verified', client_id=client.id,
                    tenant_id=client.tenant_id, actor=actor, details={'source_document_id': doc.id,
                        'company_guid': bound, 'tally_master_changed': False})
                await db.commit()
                return None
            if party.sync_status == 'verification_required':
                return issue('A previous party creation is uncertain. Review the live master in Customers & Suppliers before retrying')
            before_hash = party_master_hash(ledger) if enrich else None
            await log(db, 'party', party.id, 'invoice_party_auto_enrichment_requested' if enrich else 'invoice_party_auto_create_requested', client_id=client.id,
                tenant_id=client.tenant_id, actor=actor, details={'source_document_id': doc.id,
                    'voucher_id': voucher.id, 'company_guid': bound, 'before_hash': before_hash,
                    'fields': {field: getattr(party, field) for field in PartyInput.model_fields}})
            await db.commit()
            # The second read must still match before filling blank details.
            # Sync also verifies opening balances and bills stayed unchanged.
            await sync(client.id, party.id, replace_existing=enrich, create_only=not enrich,
                       expected_existing_hash=before_hash, db=db,
                       user=SimpleNamespace(role='ca_admin', tenant_id=client.tenant_id, email=actor))
            return None
    except PartyGroupConflict as exc:
        return {'code': 'party_group_conflict', 'message': str(exc)}
    except (HTTPException, ValueError) as exc:
        return issue(str(exc.detail if isinstance(exc, HTTPException) else exc))
    except Exception as exc:
        await db.rollback()
        return issue(f'Automatic party verification could not finish: {str(exc)[:300]}. Review Customers & Suppliers before posting')
