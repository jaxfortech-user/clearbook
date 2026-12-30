"""Exercise durable ordering and interrupted stock workflows, not just XML strings."""
import copy
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET
from app.services.linked_tally import (run_workflow, LinkedPostingError, note_xml, invoice_xml,
    details_for, verify_node, verify_cancellation, xml_root, TallyGateway, PostingStore, company_post_lock)
from app.services.trading_details import linked_note_plan


def voucher(purchase=False):
    lines = [dict(name='Pipe 25 mm & fittings', quantity='30', unit_price='10', per='Metre', amount='300', ledger_name='Purchase Account' if purchase else 'Sales Account', cost_centre='Trading')]
    notes = [dict(**{('receipt_note_no' if purchase else 'delivery_note_no'):f'NOTE-{i}'}, date=f'2026-05-{d:02d}',
        dispatch_doc_no=f'DSP-{i}', dispatched_through='Road', destination='Dubai', carrier_name='Carrier & Co',
        bill_of_lading_no=f'LR-{i}', bill_of_lading_date=f'2026-05-{d:02d}', motor_vehicle_no=f'CAR-{i}',
        consignee_name=f'Consignee {i}', consignee_address=f'Site {i}\nDubai', consignee_state='Dubai',
        consignee_country='United Arab Emirates', allocations=[dict(stock_line_index=0,quantity='10',godown='Main Warehouse',batch='Primary Batch')]) for i,d in enumerate((6,12,19),1)]
    return SimpleNamespace(id='3133a80a-d9de-4b1b-b9eb-453f1f231fa4', tenant_id='tenant', client_id='client',
        voucher_type='Purchase' if purchase else 'Sales', voucher_date=date(2026,5,19), party_name='Supplier' if purchase else 'Customer',
        invoice_subtype='item_invoice',stock_items=lines,delivery_notes=[] if purchase else notes,
        receipt_notes=notes if purchase else [],logistics_mode='linked_notes',party_address='Office 10\nDubai',
        bill_ref='INV-MAY-001',narration='May test invoice',approved_entries=[
            dict(ledger_name='Supplier' if purchase else 'Customer',amount=315,is_debit=not purchase,bill_ref='INV-MAY-001'),
            dict(ledger_name='Purchase Account' if purchase else 'Sales Account',amount=300,is_debit=purchase,cost_centre='Trading'),
            dict(ledger_name='Input VAT 5%' if purchase else 'Output VAT 5%',amount=15,is_debit=purchase)], ledger_entries=[])


class DraftGodownTests(unittest.TestCase):
    def test_sole_location_is_draft_only_and_never_learned_for_blank_keys(self):
        from app.services.linked_tally import resolve_inventory_mappings
        for purchase in (True, False):
            details = details_for(voucher(purchase))
            notes = details.delivery_notes + details.receipt_notes
            for note in notes:
                note.allocations[0].godown = ''
            catalog = {'godowns': ['Central']}
            resolve_inventory_mappings(details, catalog, {})
            self.assertFalse(notes[0].allocations[0].godown)
            for locations in ([], ['Central', 'East']):
                resolve_inventory_mappings(details, {'godowns': locations}, {}, default_missing_godown=True)
                self.assertFalse(notes[0].allocations[0].godown)
            notes[1].allocations[0].godown = 'East'
            resolve_inventory_mappings(details, catalog, {}, default_missing_godown=True)
            self.assertFalse(notes[0].allocations[0].godown)
            self.assertEqual(notes[1].allocations[0].godown, 'East')
            notes[1].allocations[0].godown = ''
            _, mappings, learned = resolve_inventory_mappings(details, catalog, {}, default_missing_godown=True)
            self.assertTrue(all(n.allocations[0].godown == 'Central' for n in notes))
            self.assertFalse(mappings['godowns'])
            self.assertNotIn('godowns', learned)


class MemoryStore:
    def __init__(self): self.state={}; self.events=[]; self.fail_on=None
    async def load(self): return copy.deepcopy(self.state)
    async def save(self,state,event,step_id=None):
        if event==self.fail_on:
            self.fail_on=None
            raise LinkedPostingError('Posting ownership changed')
        self.state=copy.deepcopy(state); self.events.append((event,step_id))


class Crash(BaseException): pass


class SimulatedTally:
    """Models observed effects and faults; this is not evidence of native acceptance."""
    def __init__(self, store):
        self.store=store; self.records={}; self.balance=Decimal(100); self.writes=[]
        self.fail_at=None; self.crash_at=None; self.corrupt_tag=None; self.double_invoice=False
        self.company_guid='test-company-guid'; self.preflight_error=None
    async def preflight(self,plan):
        if self.preflight_error: raise LinkedPostingError(self.preflight_error)
        return self.company_guid
    async def find(self,remote_id,**kwargs): return copy.deepcopy(self.records.get(remote_id))
    async def stock(self,items): return {i['name']:str(self.balance) for i in items}
    async def write(self,xml):
        node=ET.fromstring(xml).find('.//VOUCHER'); rid=node.get('REMOTEID')
        # Every write must have a durable intent and stock baseline before sending.
        assert self.store.state['steps'][rid]['state']=='sending'
        assert 'stock_before' in self.store.state['steps'][rid]
        self.writes.append(rid)
        assert rid not in self.records, 'Duplicate Create attempted'
        ET.SubElement(node,'MASTERID').text=str(len(self.records)+1)
        kind=node.findtext('VOUCHERTYPENAME')
        qty=sum(Decimal(l.findtext('BILLEDQTY').split()[0]) for l in node.findall('ALLINVENTORYENTRIES.LIST'))
        if kind in ('Delivery Note','Receipt Note'):
            self.balance+=qty*(1 if kind=='Receipt Note' else -1)
        elif self.double_invoice:
            self.balance+=qty*(1 if kind=='Purchase' else -1)
        if self.corrupt_tag:
            target=node.find(self.corrupt_tag)
            if target is not None: target.text='Wrong native value'
        self.records[rid]=node
        if self.crash_at==len(self.writes): raise Crash()
        if self.fail_at==len(self.writes): raise ConnectionError('Response lost after Tally accepted the record')


class LinkedWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self,purchase=False):
        v=voucher(purchase); store=MemoryStore(); gateway=SimulatedTally(store)
        result=await run_workflow(v,'Test Company',gateway,store)
        return v,store,gateway,result

    async def test_sales_three_distinct_deliveries_then_one_invoice_stock_once(self):
        v,store,gateway,result=await self.run_case()
        self.assertTrue(result['verified']); self.assertEqual(gateway.balance,70)
        self.assertEqual(len(gateway.records),4); self.assertEqual(gateway.writes[-1],v.id)
        notes=[n for n in gateway.records.values() if n.findtext('VOUCHERTYPENAME')=='Delivery Note']
        self.assertEqual([n.findtext('BASICSHIPVESSELNO') for n in notes],['CAR-1','CAR-2','CAR-3'])
        self.assertEqual([n.findtext('BASICBUYERNAME') for n in notes],['Consignee 1','Consignee 2','Consignee 3'])
        self.assertTrue(all(s['state']=='verified' for s in store.state['steps'].values()))

    async def test_purchase_receipts_increase_stock_once(self):
        v,store,gateway,result=await self.run_case(True)
        self.assertTrue(result['success']); self.assertEqual(gateway.balance,130)
        self.assertEqual(sum(n.findtext('VOUCHERTYPENAME')=='Receipt Note' for n in gateway.records.values()),3)
        self.assertEqual(gateway.records[v.id].findtext('VOUCHERTYPENAME'),'Purchase')

    async def test_response_lost_after_second_note_resumes_without_creating_it_again(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); gateway.fail_at=2
        with self.assertRaises(ConnectionError): await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(len(gateway.records),2); self.assertNotIn(v.id,gateway.records)
        result=await run_workflow(v,'Test Company',gateway,store)
        self.assertTrue(result['success']); self.assertEqual(len(gateway.writes),4); self.assertEqual(gateway.balance,70)

    async def test_process_crash_after_invoice_write_recovers_without_second_invoice(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); gateway.crash_at=4
        with self.assertRaises(Crash): await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(store.state['steps'][v.id]['state'],'sending')
        result=await run_workflow(v,'Test Company',gateway,store)
        self.assertTrue(result['verified']); self.assertEqual(len(gateway.writes),4)

    async def test_a_write_that_never_left_is_sent_again_at_once(self):
        """At any step, a failure before sending leaves nothing to reconcile. A lost answer still waits."""
        for at in (1, 2, 4):
            v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); original=gateway.write; tried=[]
            async def write(xml):
                tried.append(1)
                if len(tried)==at:
                    error=RuntimeError('busy'); error.write_not_sent=True
                    raise error
                return await original(xml)
            gateway.write=write
            with self.assertRaises(RuntimeError): await run_workflow(v,'Test Company',gateway,store)
            self.assertEqual(store.events[-1][0],'linked_write_not_sent')
            self.assertFalse(any(s.get('sent_at') and s['state']!='verified' for s in store.state['steps'].values()))
            result=await run_workflow(v,'Test Company',gateway,store)
            self.assertTrue(result['verified']); self.assertEqual(len(gateway.writes),4); self.assertEqual(gateway.balance,70)

    async def test_an_older_stop_is_released_only_with_proof(self):
        for proof in (True, False):
            v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); original=gateway.write
            async def lost(xml): raise ConnectionError('lost')
            gateway.write=lost
            with self.assertRaises(ConnectionError): await run_workflow(v,'Test Company',gateway,store)
            gateway.write=original; asked=[]
            async def never_sent(step,at): asked.append((step,at)); return proof
            store.never_sent=never_sent
            later=lambda: datetime.utcnow()+timedelta(hours=1)
            if proof:
                self.assertTrue((await run_workflow(v,'Test Company',gateway,store,now=later))['verified'])
                self.assertEqual((len(gateway.writes),gateway.balance),(4,70))
            else:
                with self.assertRaisesRegex(LinkedPostingError,'remains uncertain'):
                    await run_workflow(v,'Test Company',gateway,store,now=later)
                self.assertFalse(gateway.writes)
            self.assertEqual(len(asked),1)

    async def test_missing_after_uncertain_write_waits_before_recovery(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store)
        original=gateway.write
        async def did_not_arrive(xml): raise ConnectionError('Connection lost before server accepted the write')
        gateway.write=did_not_arrive
        now=datetime(2026,12,4,10)
        with self.assertRaises(ConnectionError): await run_workflow(v,'Test Company',gateway,store,now=lambda:now)
        gateway.write=original
        with self.assertRaisesRegex(LinkedPostingError,'five minutes'):
            await run_workflow(v,'Test Company',gateway,store,now=lambda:now+timedelta(seconds=20))
        self.assertEqual(gateway.writes,[])
        with self.assertRaisesRegex(LinkedPostingError, 'remains uncertain'):
            await run_workflow(v,'Test Company',gateway,store,now=lambda:now+timedelta(minutes=6))
        self.assertEqual(gateway.writes, [])

    async def test_wrong_carrier_stops_before_later_notes_and_can_be_reconciled(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); gateway.corrupt_tag='CARRIERNAME'
        with self.assertRaisesRegex(LinkedPostingError,'read-back differs'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(len(gateway.writes),1)
        rid=gateway.writes[0]; gateway.records[rid].find('CARRIERNAME').text='Carrier & Co'; gateway.corrupt_tag=None
        result=await run_workflow(v,'Test Company',gateway,store)
        self.assertTrue(result['success']); self.assertEqual(len(gateway.writes),4)

    async def test_double_stock_movement_is_not_reported_as_verified(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); gateway.double_invoice=True
        with self.assertRaisesRegex(LinkedPostingError,'Stock continuity'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertFalse(store.state['verified']); self.assertEqual(gateway.balance,40)
        with self.assertRaisesRegex(LinkedPostingError,'Stock continuity'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(len(gateway.writes),4)
        self.assertFalse(store.state['verified'])

    async def test_missing_verified_note_is_never_blindly_recreated(self):
        v,store,gateway,result=await self.run_case()
        del gateway.records[gateway.writes[0]]
        with self.assertRaisesRegex(LinkedPostingError,'previously verified'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(len(gateway.writes),4)

    async def test_company_reset_and_approved_payload_change_block_recovery(self):
        v,store,gateway,result=await self.run_case()
        gateway.company_guid='different-company'
        with self.assertRaisesRegex(LinkedPostingError,'company identity changed'):
            await run_workflow(v,'Test Company',gateway,store)
        gateway.company_guid='test-company-guid'; v.narration='Changed approved text'
        with self.assertRaisesRegex(LinkedPostingError,'company identity changed'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(len(gateway.writes),4)

    async def test_ownership_loss_before_write_stops_all_tally_writes(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); store.fail_on='linked_write_started'
        with self.assertRaisesRegex(LinkedPostingError,'ownership changed'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(gateway.writes,[])

    async def test_tracking_disabled_sends_no_write_or_plan_reservation(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store); gateway.preflight_error='Enable tracking numbers'
        with self.assertRaisesRegex(LinkedPostingError,'tracking'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(store.state,{}); self.assertEqual(gateway.writes,[])

    async def test_unexpected_preexisting_identity_is_not_silently_adopted(self):
        v=voucher(); store=MemoryStore(); gateway=SimulatedTally(store)
        plan=linked_note_plan(v.id,details_for(v)); gateway.records[plan[0]['remote_id']]=ET.fromstring(note_xml(v,'Test Company',plan[0])).find('.//VOUCHER')
        with self.assertRaisesRegex(LinkedPostingError,'unexpected Tally record'):
            await run_workflow(v,'Test Company',gateway,store)
        self.assertEqual(gateway.writes,[])

    async def test_cancel_requires_every_created_record_not_just_parent(self):
        v,store,gateway,result=await self.run_case(); v.tally_linked_posting=store.state
        for node in gateway.records.values(): ET.SubElement(node,'ISCANCELLED').text='Yes'
        gateway.records[gateway.writes[0]].find('ISCANCELLED').text='No'
        client=SimpleNamespace()
        with patch('app.services.linked_tally.TallyGateway',return_value=gateway):
            with self.assertRaisesRegex(LinkedPostingError,'every created linked note'):
                await verify_cancellation(v,client)
            gateway.records[gateway.writes[0]].find('ISCANCELLED').text='Yes'
            self.assertTrue(await verify_cancellation(v,client))


class NativeMappingTests(unittest.TestCase):
    def test_invalid_xml_text_and_blank_locations_rejected_before_posting(self):
        from pydantic import ValidationError
        for field,value in [('carrier_name','Bad\x01carrier'),('delivery_note_no','Bad\x02note')]:
            v=voucher(); v.delivery_notes[0][field]=value
            with self.assertRaises(ValidationError): details_for(v)
        v=voucher(); v.delivery_notes[0]['allocations'][0]['godown']='   '
        # Unresolved draft locations can be saved; live readiness rejects them.
        self.assertEqual(details_for(v).delivery_notes[0].allocations[0].godown, "")
    def test_item_credit_and_debit_notes_move_stock_in_the_return_direction(self):
        from app.api.v1.tally import _build_voucher_xml
        for kind,stock_ledger,inward in [('Credit Note','Sales Returns',True),('Debit Note','Purchase Returns',False)]:
            entries=[dict(ledger_name='Party',amount=105,is_debit=not inward,bill_ref='ORIGINAL'),
                     dict(ledger_name=stock_ledger,amount=100,is_debit=inward),
                     dict(ledger_name='VAT',amount=5,is_debit=inward)]
            item=dict(name='Returned item',quantity=10,unit_price=10,per='Pcs',amount=100,ledger_name=stock_ledger,
                      godown='Main Warehouse',batch='Primary Batch')
            node=ET.fromstring(_build_voucher_xml('Test',kind,date(2026,5,26),'Return',entries,stock_items=[item],invoice_subtype='item_invoice')).find('.//VOUCHER')
            inv=node.find('ALLINVENTORYENTRIES.LIST')
            self.assertEqual(inv.findtext('ISDEEMEDPOSITIVE'),'Yes' if inward else 'No')
            self.assertEqual(Decimal(inv.findtext('AMOUNT')),Decimal(-100 if inward else 100))
            self.assertEqual(inv.findtext('ACCOUNTINGALLOCATIONS.LIST/LEDGERNAME'),stock_ledger)
            self.assertFalse(any(e.findtext('LEDGERNAME')==stock_ledger for e in node.findall('LEDGERENTRIES.LIST')))
    def test_fields_tracking_and_escaping_roundtrip_and_mismatch(self):
        v=voucher(); details=details_for(v); plan=linked_note_plan(v.id,details)
        for n in plan:
            expected=ET.fromstring(note_xml(v,'Test & Company',n)).find('.//VOUCHER')
            self.assertTrue(verify_node(expected,expected)['verified'])
            actual=copy.deepcopy(expected)
            actual.find('ALLINVENTORYENTRIES.LIST/BATCHALLOCATIONS.LIST/TRACKINGNUMBER').text='wrong-tracking'
            self.assertFalse(verify_node(actual,expected)['verified'])
        self.assertEqual(expected.findtext('CARRIERNAME'),'Carrier & Co')
        self.assertEqual(expected.findtext('BILLOFLADINGDATE'),'20260519')

    def test_untracked_extra_stock_line_and_wrong_financial_direction_fail(self):
        v=voucher(); d=details_for(v); plan=linked_note_plan(v.id,d)
        expected=ET.fromstring(invoice_xml(v,'Test',d,plan)).find('.//VOUCHER')
        actual=copy.deepcopy(expected)
        line=copy.deepcopy(actual.find('ALLINVENTORYENTRIES.LIST'))
        for batch in line.findall('BATCHALLOCATIONS.LIST'): line.remove(batch)
        actual.append(line)
        self.assertFalse(verify_node(actual,expected,financial=True,stock_items=v.stock_items)['verified'])
        actual=copy.deepcopy(expected); actual.find('LEDGERENTRIES.LIST/AMOUNT').text='315.00'
        self.assertFalse(verify_node(actual,expected,financial=True,stock_items=v.stock_items)['verified'])

    def native_invoice(self):
        v=voucher(True); details=details_for(v); plan=linked_note_plan(v.id,details)
        expected=ET.fromstring(invoice_xml(v,'Test',details,plan)).find('.//VOUCHER')
        actual=copy.deepcopy(expected)
        originals=actual.findall('LEDGERENTRIES.LIST') + actual.findall('ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST')
        for row in originals:
            empty=ET.SubElement(row,'BILLALLOCATIONS.LIST')
            ET.SubElement(empty,'NAME'); ET.SubElement(empty,'AMOUNT')
            alias=copy.deepcopy(row); alias.tag='ALLLEDGERENTRIES.LIST'; actual.append(alias)
        return v,expected,actual

    def test_native_invoice_empty_bills_and_projected_ledgers_do_not_double_count(self):
        v,expected,actual=self.native_invoice()
        result=verify_node(actual,expected,financial=True,stock_items=v.stock_items)
        self.assertTrue(result['verified'],result)

    def test_real_bill_with_missing_amount_is_not_treated_as_empty(self):
        v,expected,actual=self.native_invoice()
        bill=actual.find('LEDGERENTRIES.LIST/BILLALLOCATIONS.LIST')
        bill.find('AMOUNT').text=None
        with self.assertRaisesRegex(LinkedPostingError,'bill allocation without an amount'):
            verify_node(actual,expected,financial=True,stock_items=v.stock_items)

    def test_conflicting_financial_projection_is_rejected(self):
        v,expected,actual=self.native_invoice()
        actual.find('ALLLEDGERENTRIES.LIST/AMOUNT').text='12345'
        with self.assertRaisesRegex(LinkedPostingError,'export views disagree'):
            verify_node(actual,expected,financial=True,stock_items=v.stock_items)

    def test_tally_enum_prefixes_cleaned_but_external_entities_rejected(self):
        root=xml_root('<ENVELOPE><BATCHNAME>&#4; Primary Batch</BATCHNAME><X>&#x4; A &amp; B</X></ENVELOPE>')
        self.assertEqual(root.findtext('BATCHNAME').strip(),'Primary Batch')
        self.assertEqual(root.findtext('X').strip(),'A & B')
        with self.assertRaises(LinkedPostingError): xml_root('<!DOCTYPE x><ENVELOPE/>')

    def test_note_after_invoice_date_rejected(self):
        v=voucher(); v.delivery_notes[-1]['date']='2026-05-20'
        with self.assertRaisesRegex(LinkedPostingError,'after the invoice'):
            details_for(v)


class ExportSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_reject_cannot_bypass_linked_posting_cancellation(self):
        from app.api.v1.vouchers import reject_voucher
        from fastapi import HTTPException
        for status in ('approved','posting_to_tally','verification_failed','synced_to_tally'):
            row=SimpleNamespace(status=status,tally_linked_posting={'steps':{}})
            result=MagicMock(); result.scalar_one_or_none.return_value=row
            db=SimpleNamespace(execute=AsyncMock(return_value=result),commit=AsyncMock())
            with self.assertRaises(HTTPException) as error:
                await reject_voucher('invoice',SimpleNamespace(reason='Discard'),db,SimpleNamespace(role='super_admin'))
            self.assertEqual(error.exception.status_code,409)
            db.commit.assert_not_awaited()
    async def test_durable_store_rejects_lost_claim_before_commit(self):
        db=SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(rowcount=0)),rollback=AsyncMock(),commit=AsyncMock())
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=db); context.__aexit__=AsyncMock(return_value=False)
        store=PostingStore(voucher(),'Test','old-claim')
        with patch('app.services.linked_tally.AsyncSessionLocal',return_value=context):
            with self.assertRaisesRegex(LinkedPostingError,'ownership changed'):
                await store.save({'steps':{}},'linked_write_started','note-id')
        db.commit.assert_not_awaited(); db.rollback.assert_awaited_once()
        query=db.execute.await_args.args[0]
        self.assertIn('old-claim',query.compile().params.values())
        self.assertIn('tenant',query.compile().params.values())

    async def test_company_lock_is_released_when_worker_fails(self):
        locked=MagicMock(); locked.scalar_one.return_value=True
        connection=SimpleNamespace(execute=AsyncMock(return_value=locked))
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=connection); context.__aexit__=AsyncMock(return_value=False)
        with patch('app.services.linked_tally.engine') as engine:
            engine.connect.return_value=context
            with self.assertRaisesRegex(ValueError,'worker failed'):
                async with company_post_lock(SimpleNamespace(tenant_id='tenant'),'Test'):
                    raise ValueError('worker failed')
        self.assertEqual(connection.execute.await_count,2)
        self.assertIn('pg_advisory_unlock',str(connection.execute.await_args.args[0]))

    async def test_busy_company_does_not_unlock_another_workers_lock(self):
        locked=MagicMock(); locked.scalar_one.return_value=False
        connection=SimpleNamespace(execute=AsyncMock(return_value=locked))
        context=MagicMock(); context.__aenter__=AsyncMock(return_value=connection); context.__aexit__=AsyncMock(return_value=False)
        with patch('app.services.linked_tally.engine') as engine:
            engine.connect.return_value=context
            with self.assertRaisesRegex(LinkedPostingError,'Another Clearbook posting'):
                async with company_post_lock(SimpleNamespace(tenant_id='tenant'),'Test'):
                    self.fail('Busy lock entered')
        self.assertEqual(connection.execute.await_count,1)
    async def test_preexisting_manual_note_with_same_source_number_blocks_create(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(2026,5,1),date(2026,5,31))
        raw='<ENVELOPE><COLLECTION><VOUCHER REMOTEID="manual"><VOUCHERTYPENAME>Delivery Note</VOUCHERTYPENAME><REFERENCE>NOTE-1</REFERENCE></VOUCHER></COLLECTION></ENVELOPE>'
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(return_value=raw)):
            with self.assertRaisesRegex(LinkedPostingError,'already uses this source number'):
                await gateway.find('our-id',source_number='NOTE-1',voucher_type='Delivery Note')

    async def test_native_reduced_export_must_not_hide_imported_clearbook_identity(self):
        v=voucher(True)
        note=linked_note_plan(v.id,details_for(v))[0]
        actual=ET.fromstring(note_xml(v,'Test',note)).find('.//VOUCHER')
        actual.find('GUID').text='native-company-guid-00000005'
        reduced=copy.deepcopy(actual)
        reduced.set('REMOTEID','native-company-guid-00000005')
        def export(client,xml):
            request=ET.fromstring(xml)
            fetch=request.findtext('.//FETCH') or ''
            node=actual if '*' in fetch.split(',') else reduced
            return '<ENVELOPE><COLLECTION>'+ET.tostring(node,encoding='unicode')+'</COLLECTION></ENVELOPE>'
        gateway=TallyGateway(SimpleNamespace(),'Test',date(2026,5,1),date(2026,5,31))
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(side_effect=export)) as route:
            for args in ({'source_number':note['number'],'voucher_type':'Receipt Note'},{}):
                found=await gateway.find(note['remote_id'],**args)
                self.assertIsNotNone(found)
                self.assertEqual(found.get('REMOTEID'),note['remote_id'])
                expected=ET.fromstring(note_xml(v,'Test',note)).find('.//VOUCHER')
                self.assertTrue(verify_node(found,expected)['verified'])
        self.assertTrue(all(ET.fromstring(call.args[1]).findtext('HEADER/TALLYREQUEST')=='Export'
                            for call in route.await_args_list))

    async def test_stock_note_empty_ledger_placeholders_are_not_financial_entries(self):
        v=voucher(True); note=linked_note_plan(v.id,details_for(v))[0]
        expected=ET.fromstring(note_xml(v,'Test',note)).find('.//VOUCHER')
        actual=copy.deepcopy(expected)
        for tag in ('LEDGERENTRIES.LIST','ALLLEDGERENTRIES.LIST'):
            row=ET.SubElement(actual,tag)
            ET.SubElement(row,'LEDGERNAME')
            ET.SubElement(row,'AMOUNT')
        self.assertTrue(verify_node(actual,expected)['verified'])
        for tag,value in (('LEDGERNAME','Bank'),('AMOUNT','0'),('AMOUNT','4200')):
            changed=copy.deepcopy(actual)
            changed.find('LEDGERENTRIES.LIST/'+tag).text=value
            self.assertFalse(verify_node(changed,expected)['checks']['no_financial_ledger_rows'])
        changed=copy.deepcopy(actual)
        bill=ET.SubElement(changed.find('LEDGERENTRIES.LIST'),'BILLALLOCATIONS.LIST')
        ET.SubElement(bill,'NAME').text='INV-1'
        self.assertFalse(verify_node(changed,expected)['checks']['no_financial_ledger_rows'])

    async def test_explicit_guid_can_identify_export_without_remote_attribute(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(2026,5,1),date(2026,5,31))
        raw='<ENVELOPE><COLLECTION><VOUCHER><GUID>our-id</GUID><DATE>20260519</DATE></VOUCHER><VOUCHER><GUID>foreign-id</GUID><DATE>20260519</DATE></VOUCHER></COLLECTION></ENVELOPE>'
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(return_value=raw)):
            self.assertEqual((await gateway.find('our-id')).findtext('GUID'),'our-id')

    async def test_date_changed_outside_original_window_still_finds_existing_identity(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(2026,5,1),date(2026,5,31))
        raw='<ENVELOPE><COLLECTION><VOUCHER REMOTEID="our-id"><DATE>20260615</DATE></VOUCHER></COLLECTION></ENVELOPE>'
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(return_value=raw)) as route:
            self.assertEqual((await gateway.find('our-id')).findtext('DATE'),'20260615')
        first_query=route.await_args_list[0].args[1]
        detail_query=route.await_args_list[1].args[1]
        self.assertIn('19000101',first_query)
        self.assertIn('<SVFROMDATE>20260615</SVFROMDATE>',detail_query)
    async def test_incomplete_export_does_not_prove_absence(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(2026,5,1),date(2026,5,31))
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(return_value='<ENVELOPE><BODY/></ENVELOPE>')):
            with self.assertRaisesRegex(LinkedPostingError,'absence cannot'):
                await gateway.find('remote')

    def test_warehouse_on_a_linked_invoice_never_moves_stock_twice(self):
        for kind in ('Purchase','Sales'):
            purchase=kind=='Purchase'
            notes=[{'receipt_note_no' if purchase else 'delivery_note_no':number,'date':'2026-06-03',
                    'allocations':[dict(stock_line_index=0,quantity=quantity,godown=godown,batch='C01')]}
                   for number,quantity,godown in (('N-1',12,'Main'),('N-2',8,'Other'))]
            def lines(**place):
                v=SimpleNamespace(id='v',voucher_type=kind,invoice_subtype='item_invoice',logistics_mode='linked_notes',
                    stock_items=[dict(name='Reel',quantity=20,unit_price=40,per='Pcs',amount=800,ledger_name='Goods',**place)],
                    receipt_notes=notes if purchase else [],delivery_notes=[] if purchase else notes,party_address=None,
                    voucher_date=date(2026,6,3),party_name='Party',narration='',bill_ref='I-1',approved_entries=None,
                    ledger_entries=[dict(ledger_name='Goods',amount=800,is_debit=purchase),
                                    dict(ledger_name='Party',amount=800,is_debit=not purchase)])
                details=details_for(v)
                xml=invoice_xml(v,'Test',details,linked_note_plan(v.id,details))
                return xml,ET.fromstring(xml).findall('.//BATCHALLOCATIONS.LIST')
            xml,rows=lines(godown='Main',batch='C01')
            self.assertEqual([r.findtext('ACTUALQTY') for r in rows],['12.000000 Pcs','8.000000 Pcs'])
            self.assertTrue(all(r.findtext('TRACKINGNUMBER') for r in rows))
            self.assertEqual(xml,lines()[0])

    async def test_new_batch_waits_in_preparation_but_never_posts(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(2026,6,8),date(2026,6,8))
        catalog=dict(tracking_enabled=True,company_guid='g',godowns=['Main'],unit_precision={},batches={},
                     stock_items=[dict(name='Reel',unit='Pcs',batchwise=True)])
        plan=[dict(number='DN-1',voucher_type='Delivery Note',details={'date':'2026-06-08'},
                   items=[dict(name='Reel',per='Pcs',quantity='6',godown='Main',batch='C01')])]
        gateway.stock_collection=AsyncMock(return_value={'Reel':ET.fromstring('<STOCKITEM><OPENINGBALANCE/></STOCKITEM>')})
        gateway._vouchers=AsyncMock(return_value=[]); gateway.stock=AsyncMock(return_value={'Reel':'0'})
        snapshot=[]
        result=await gateway.readiness(plan,catalog,availability=True,stock_snapshot=snapshot)
        self.assertEqual([i['code'] for i in result['issues']],['insufficient_stock'])
        self.assertEqual((snapshot[0]['key'],snapshot[0]['available']),(['Reel','Main','C01','Pcs'],'0'))
        with self.assertRaisesRegex(LinkedPostingError,'verified batch'):
            await gateway.preflight(plan,catalog)
        plan[0]['items'][0]['batch']=''
        result=await gateway.readiness(plan,catalog,availability=True,stock_snapshot=[])
        self.assertEqual([i['code'] for i in result['issues']],['batch_review'])

    async def test_empty_collection_ignores_company_voucher_counter(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(1900,1,1),date(2100,12,31))
        raw='<ENVELOPE><BODY><DESC><CMPINFO><VOUCHER>0</VOUCHER></CMPINFO></DESC><DATA><COLLECTION ISCMPDEPTYPE="Yes" /></DATA></BODY></ENVELOPE>'
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(return_value=raw)):
            self.assertEqual(await gateway._vouchers(gateway.first,gateway.last,'GUID,Date,IsCancelled,IsOptional'),[])

    async def test_collection_keeps_actual_vouchers_and_excludes_summary(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(1900,1,1),date(2100,12,31))
        raw='<ENVELOPE><BODY><DESC><CMPINFO><VOUCHER>1</VOUCHER></CMPINFO></DESC><DATA><COLLECTION><VOUCHER><GUID>real-voucher</GUID><DATE>20260501</DATE></VOUCHER></COLLECTION></DATA></BODY></ENVELOPE>'
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(return_value=raw)):
            rows=await gateway._vouchers(gateway.first,gateway.last,'GUID,Date,IsCancelled,IsOptional')
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0].findtext('GUID'),'real-voucher')

    async def test_duplicate_remote_ids_are_rejected(self):
        gateway=TallyGateway(SimpleNamespace(),'Test',date(2026,5,1),date(2026,5,31))
        raw='<ENVELOPE><COLLECTION><VOUCHER REMOTEID="same"/><VOUCHER REMOTEID="same"/></COLLECTION></ENVELOPE>'
        with patch('app.services.linked_tally.route_tally_xml',new=AsyncMock(return_value=raw)):
            with self.assertRaisesRegex(LinkedPostingError,'Duplicate Tally remote'):
                await gateway.find('same')


if __name__=='__main__': unittest.main()
