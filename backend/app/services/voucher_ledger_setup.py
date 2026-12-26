"""Create only approved standard sales/purchase ledgers required by one voucher."""
from fastapi import HTTPException
from sqlalchemy import select
from app.models.ledger import Ledger
from app.services.linked_tally import TallyGateway, inventory_key, txt, xml_root, company_post_lock
from app.services.trading_details import normalize_stock_items
from app.services.audit_service import log as audit_log
from app.core.tally_routing import route_tally_xml


async def ledger_proposals(db, client, voucher):
    entries = voucher.approved_entries or voucher.ledger_entries or []
    if isinstance(entries, str):
        import json
        entries = json.loads(entries)
    names = {inventory_key(row.get('ledger_name') or '') for row in entries +
             normalize_stock_items(voucher.stock_items, voucher.voucher_type) if isinstance(row, dict)}
    names.discard('')
    rows = (await db.execute(select(Ledger).where(Ledger.tenant_id == client.tenant_id, Ledger.client_id == client.id,
                                                 Ledger.is_active == True))).scalars().all()
    grouped = {}
    for row in rows:
        key = inventory_key(row.tally_name)
        if key in names:
            grouped.setdefault(key, []).append(row)
    # Party and tax masters have separate verified workflows. Never guess their
    # group from debit/credit direction or copy the tenant's entire chart.
    voucher_kind=(voucher.voucher_type or '').strip().casefold()
    expected_group = {'purchase': 'Purchase Accounts', 'sales': 'Sales Accounts'}.get(voucher_kind)
    return_groups={
        ('credit note',inventory_key('Sales Return')):('Sales Return','Sales Accounts'),
        ('debit note',inventory_key('Purchase Return')):('Purchase Return','Purchase Accounts'),
    }
    canonical = {key: {'name': name, 'group': group}
                 for (kind, key), (name, group) in return_groups.items()
                 if kind == voucher_kind and key in names}
    # Bank fees have a known expense group and may be created only as part of
    # the explicitly approved invoice posting workflow.
    bank_charges_key = inventory_key('Bank Charges')
    if voucher_kind == 'purchase' and bank_charges_key in names:
        canonical[bank_charges_key] = {'name': 'Bank Charges', 'group': 'Indirect Expenses'}
    # These canonical ledgers have known groups. The extraction-time tenant
    # chart can contain an older guessed group, so don't infer from that record.
    from app.services.expense_selection import SERVICE_ACCOUNTS
    def permitted(row):
        if expected_group and row.group == expected_group:
            return True
        return ((voucher.voucher_type or '').lower() == 'purchase'
                and (row.tally_name, row.group) in SERVICE_ACCOUNTS.values())

    result={key: {'name': matches[0].tally_name, 'group': matches[0].group}
            for key, matches in grouped.items() if len(matches) == 1 and expected_group
            and permitted(matches[0]) and key != inventory_key(voucher.party_name or '')}
    result.update(canonical)
    return result


async def create_reviewed_ledgers(db, client, voucher, items, company_guid, actor):
    from app.api.v1.tally import _create_ledger_xml
    if not items or len(items) > 20:
        raise HTTPException(422, 'Review at least one missing ledger')
    proposals = await ledger_proposals(db, client, voucher)
    if len({inventory_key(item['name']) for item in items}) != len(items) or any(
        proposals.get(inventory_key(item['name'])) != item for item in items):
        raise HTTPException(409, 'Ledger definitions changed or are not required by this voucher. Refresh the plan and review again')
    saved_guid = (client.tally_setup or {}).get('company_guid')
    if not saved_guid or company_guid != saved_guid:
        raise HTTPException(409, 'Refresh and verify the company identity before creating ledgers')
    gateway = TallyGateway(client, client.tally_company, voucher.voucher_date, voucher.voucher_date)
    async with company_post_lock(client, client.tally_company):
        company = await gateway.object('Company', client.tally_company, ['Name', 'GUID'])
        if txt(company, 'GUID') != saved_guid:
            raise HTTPException(409, 'The connected Tally company identity changed; no ledgers were created')

        async def catalog():
            nodes = await gateway.collection('VoucherLedgerSetup', 'Ledger', ['Name', 'Parent'])
            result = {}
            for node in nodes:
                key = inventory_key(txt(node, 'NAME') or node.get('NAME', ''))
                if key in result:
                    raise HTTPException(409, 'Tally returned ambiguous ledger names')
                result[key] = node
            return result

        current = await catalog()
        from app.services.source_decisions import equivalent_account
        aliases = set()
        # Validate every existing target before creating any missing master.
        for item in items:
            node = current.get(inventory_key(item['name']))
            alias = equivalent_account(item["name"])
            if alias in aliases or (node is None and any(equivalent_account(k) == alias for k in current)):
                raise HTTPException(409, "Review equivalent accounts before creating another ledger.")
            aliases.add(alias)
            if node is not None and inventory_key(txt(node, 'PARENT')) != inventory_key(item['group']):
                raise HTTPException(409, 'An existing Tally ledger has a different group; review it before continuing')
        await audit_log(db, 'voucher', voucher.id, 'ledger_setup_approved', client_id=client.id,
                        tenant_id=client.tenant_id, actor=actor,
                        details={'company_guid': saved_guid, 'ledgers': items})
        await db.commit()
        verified = []
        for item in items:
            key = inventory_key(item['name'])
            if key not in current:
                try:
                    xml = _create_ledger_xml(client.tally_company, item['name'], item['group'])
                    xml_root(await route_tally_xml(client, xml))
                except Exception as exc:
                    raise HTTPException(409, 'Ledger creation is not verified. Refresh the plan before retrying; no invoice was posted') from exc
                current = await catalog()
            node = current.get(key)
            if node is None or inventory_key(txt(node, 'PARENT')) != inventory_key(item['group']):
                raise HTTPException(409, 'Tally did not verify the ledger name and group. No invoice was posted')
            verified.append(item)
        await audit_log(db, 'voucher', voucher.id, 'ledger_setup_verified', client_id=client.id,
                        tenant_id=client.tenant_id, actor=actor,
                        details={'company_guid': saved_guid, 'ledgers': verified})
        await db.commit()
        return {'verified': True, 'ledgers': verified}


async def ensure_approved_invoice_ledgers(db, client, voucher, *, allow_create=False, actor='system'):
    """Create and verify only approved sales/purchase and return ledgers."""
    if (voucher.voucher_type or '').strip().casefold() not in ('sales', 'purchase', 'credit note', 'debit note'):
        return
    proposals = await ledger_proposals(db, client, voucher)
    if not proposals:
        return
    gateway = TallyGateway(client, client.tally_company, voucher.voucher_date, voucher.voucher_date)
    nodes = await gateway.collection('InvoiceLedgerPreparation', 'Ledger', ['Name', 'Parent'])
    current = {}
    for node in nodes:
        key = inventory_key(txt(node, 'NAME') or node.get('NAME', ''))
        if key in current:
            raise HTTPException(409, 'Tally returned ambiguous ledger names; no invoice ledgers were created')
        current[key] = node
    missing = []
    for key, item in proposals.items():
        node = current.get(key)
        if node is None:
            missing.append(item)
        elif inventory_key(txt(node, 'PARENT')) != inventory_key(item['group']):
            from app.services.expense_selection import expense_groups_compatible
            if not expense_groups_compatible(item['name'], item['group'], txt(node, 'PARENT')):
                raise HTTPException(409, f"Ledger '{item['name']}' has a conflicting group. Review its existing master")
    if missing:
        if not allow_create or voucher.status not in ('approved', 'queued_for_tally'):
            raise HTTPException(409, 'A CA admin must approve and post this voucher to create its missing standard ledgers automatically')
        await create_reviewed_ledgers(db, client, voucher, missing,
            (client.tally_setup or {}).get('company_guid'), actor)
