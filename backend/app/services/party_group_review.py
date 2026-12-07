"""Prepare and execute an explicit, source-backed party-group correction."""
from fastapi import HTTPException
from sqlalchemy import select
from app.models.document import Document
from app.models.party import Party
from app.services.linked_tally import TallyGateway, company_post_lock, inventory_key, txt, xml_root
from app.services.invoice_party_setup import source_details_match, live_details
from app.services.audit_service import log
from app.core.tally_routing import route_tally_xml


REVIEWABLE_GROUPS = {'Indirect Expenses', 'Direct Expenses', 'Sales Accounts', 'Purchase Accounts'}


async def read_group_fix(db, client, voucher):
    from app.api.v1.parties import document_party_draft, PartyInput, read_xml, party_master_hash
    if (voucher.voucher_type or '').lower() not in ('sales', 'purchase') or not voucher.document_id:
        return None
    doc = (await db.execute(select(Document).where(Document.id == voucher.document_id,
        Document.client_id == client.id, Document.tenant_id == client.tenant_id))).scalar_one_or_none()
    if not doc:
        return None
    source = document_party_draft(doc, client)
    draft = source['draft']
    kind = 'customer' if voucher.voucher_type.lower() == 'sales' else 'supplier'
    if draft['kind'] != kind or inventory_key(draft['name']) != inventory_key(voucher.party_name):
        return None
    if not source_details_match(doc, draft):
        return None
    gateway = TallyGateway(client, client.tally_company, voucher.voucher_date, voucher.voucher_date)
    company = await gateway.object('Company', client.tally_company, ['Name', 'GUID'])
    bound = (client.tally_setup or {}).get('company_guid')
    if not bound or txt(company, 'GUID') != bound:
        raise HTTPException(409, 'The connected Tally company identity changed; no correction was made')
    root = xml_root(await route_tally_xml(client, read_xml(client.tally_company, draft['name'])))
    matches = [node for node in root.iter('LEDGER')
        if inventory_key(node.get('NAME') or txt(node, 'NAME')) == inventory_key(draft['name'])]
    if len(matches) != 1:
        raise HTTPException(409, 'The existing party master could not be identified uniquely')
    ledger = matches[0]
    old_group = txt(ledger, 'PARENT')
    new_group = 'Sundry Debtors' if kind == 'customer' else 'Sundry Creditors'
    if old_group not in REVIEWABLE_GROUPS or old_group == new_group:
        return None
    # A name/group correction cannot override another tax identity.
    if txt(ledger, 'VATTINNUMBER') and txt(ledger, 'VATTINNUMBER') != draft['trn']:
        return None
    if txt(ledger, 'ISBILLWISEON').casefold() != 'yes':
        return None
    details = live_details(ledger, draft, voucher.voucher_date)
    if any(inventory_key(details[field]) != inventory_key(draft[field]) for field in ('address', 'city', 'country')):
        return None
    validated = PartyInput.model_validate(details)
    party = (await db.execute(select(Party).where(Party.client_id == client.id,
        Party.tenant_id == client.tenant_id, Party.name_key == inventory_key(draft['name'])).with_for_update())).scalar_one_or_none()
    if party and party.trn and party.trn != draft['trn']:
        return None
    proposal = {'name': draft['name'], 'old_group': old_group, 'new_group': new_group,
        'trn': draft['trn'], 'company': client.tally_company, 'company_guid': bound,
        'source_document_id': doc.id, 'source_hash': source['source_hash'],
        'existing_hash': party_master_hash(ledger), 'party_version': party.version if party else None}
    return proposal, validated, party


async def propose_party_group_fix(db, client, voucher):
    result = await read_group_fix(db, client, voucher)
    return result[0] if result else None


async def apply_party_group_fix(db, client, voucher, proposal, user):
    from app.api.v1.parties import sync
    if user.role not in ('ca_admin', 'super_admin'):
        raise HTTPException(403, 'A CA admin must review the existing party-group correction')
    if user.role != 'super_admin' and user.tenant_id != client.tenant_id:
        raise HTTPException(404, 'Client not found')
    if voucher.status not in ('draft', 'pending_approval', 'approved') or voucher.tally_linked_posting:
        raise HTTPException(409, 'Party correction is locked after posting begins')
    async with company_post_lock(client, client.tally_company):
        result = await read_group_fix(db, client, voucher)
        if not result or result[0] != proposal:
            raise HTTPException(409, 'The source or Tally master changed after review. Refresh the saved plan and review the new proposal')
        current, validated, party = result
        fields = validated.model_dump()
        if party is None:
            party = Party(client_id=client.id, tenant_id=client.tenant_id,
                name_key=inventory_key(current['name']), source_document_id=current['source_document_id'],
                source_data_hash=current['source_hash'], version=1, **fields)
            db.add(party)
            await db.flush()
        else:
            for key, value in fields.items():
                setattr(party, key, value)
            party.version += 1
        party.sync_status = 'pending'
        prepared_version = party.version
        await log(db, 'party', party.id, 'invoice_party_group_correction_reviewed',
            client_id=client.id, tenant_id=client.tenant_id, actor=user.email,
            details={'proposal': current, 'fields': fields, 'voucher_id': voucher.id})
        await db.commit()
        # Native sync checks this fingerprint again before Alter, then verifies
        # the group, tax/mailing details and unchanged opening balances/bills.
        await sync(client.id, party.id, replace_existing=True,
            expected_existing_hash=current['existing_hash'], expected_party_version=prepared_version, db=db, user=user)
        return {'verified': True, 'party_name': current['name'], 'group': current['new_group']}
