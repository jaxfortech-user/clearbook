import copy
import unittest
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from app.services.return_stock import prepare_return_stock
from app.services.ai_extraction_service import suggest_voucher_entries
from app.services.trading_details import normalize_stock_items,verify_stock_readback
from app.api.v1.tally import _build_voucher_xml


class ReturnStockTests(unittest.IsolatedAsyncioTestCase):
    def fixtures(self,customer=False):
        kind='Credit Note' if customer else 'Debit Note'
        data=dict(document_type='credit_note',invoice_subtype='item_invoice',
            vendor_name='Own Company' if customer else 'Supplier LLC',
            buyer_name='Customer LLC' if customer else 'Own Company',
            document_date='2026-05-20',reference_invoice_number='INV-1',total_amount=56.7,
            subtotal=54,vat_amount=2.7,vat_rate=5,
            source_text='Original invoice: INV-1. Physical return reference RET-1.',
            line_items=[dict(description='SKU1 / Brass ball valve 1/2 inch',quantity=3,unit='Pcs',unit_price=18,amount=54)])
        doc=NS(id='source',tenant_id='firm',client_id='client',extracted_data=data)
        original=NS(party_name='Customer LLC' if customer else 'Supplier LLC',
                    voucher_type='Sales' if customer else 'Purchase',stock_items=[dict(
                    name='Brass ball valve 1/2 inch',quantity=80,per='Pcs',unit_price=18,amount=1440)])
        note=NS(id='evidence',extracted_data=dict(document_number='RET-1',document_date='2026-05-20',
            source_text=('Customer' if customer else 'Supplier')+' goods return note\nOriginal invoice: INV-1\n'+
                        ('Into' if customer else 'Out of')+' Main Warehouse; returned\nBatch: Primary Batch.',
            line_items=copy.deepcopy(data['line_items'])))
        db=NS(execute=AsyncMock(side_effect=[NS(scalars=lambda:NS(all=lambda:[original])),
                                           NS(scalars=lambda:NS(all=lambda:[])),
                                           NS(scalars=lambda:NS(all=lambda:[note]))]))
        suggestion=suggest_voucher_entries(data,own_company='Own Company')
        return kind,doc,original,note,db,suggestion

    async def test_multiple_returns_cannot_exceed_original_quantity(self):
        kind,doc,original,note,db,suggestion=self.fixtures()
        returned=NS(stock_items=[dict(name='Brass ball valve 1/2 inch',quantity=79,per='Pcs',unit_price=18,amount=1422)])
        db.execute.side_effect=[NS(scalars=lambda:NS(all=lambda:[original])),NS(scalars=lambda:NS(all=lambda:[returned])),NS(scalars=lambda:NS(all=lambda:[note]))]
        with self.assertRaises(HTTPException):
            await prepare_return_stock(db,doc,normalize_stock_items(suggestion['stock_items'],kind),kind)

    async def test_supplier_and_customer_returns_retain_source_items_and_location(self):
        for customer in (False,True):
            kind,doc,_,_,db,suggestion=self.fixtures(customer)
            self.assertEqual(suggestion['voucher_type'],kind)
            self.assertEqual(len(suggestion['stock_items']),1)
            rows=await prepare_return_stock(db,doc,normalize_stock_items(suggestion['stock_items'],kind),kind)
            self.assertEqual(rows[0]['name'],'Brass ball valve 1/2 inch')
            self.assertEqual(rows[0]['godown'],'Main Warehouse')
            self.assertEqual(rows[0]['batch'],'Primary Batch')
            self.assertEqual(rows[0]['ledger_name'],'Sales Return' if customer else 'Purchase Return')
            for call in db.execute.await_args_list:
                sql=str(call.args[0])
                self.assertIn('tenant_id',sql)
                self.assertIn('client_id',sql)

    async def test_mismatched_quantity_direction_invoice_date_or_missing_location_blocks(self):
        for issue in ('quantity','direction','invoice','date','warehouse','party','unit','excess'):
            with self.subTest(issue=issue):
                kind,doc,original,note,db,suggestion=self.fixtures()
                if issue=='quantity': note.extracted_data['line_items'][0]['quantity']=4
                if issue=='direction': note.extracted_data['source_text']=note.extracted_data['source_text'].replace('Supplier','Customer')
                if issue=='invoice': note.extracted_data['source_text']=note.extracted_data['source_text'].replace('INV-1','INV-2')
                if issue=='date': note.extracted_data['document_date']='2026-05-21'
                if issue=='warehouse': note.extracted_data['source_text']=note.extracted_data['source_text'].replace('Out of Main Warehouse','Warehouse unknown')
                if issue=='party': original.party_name='Different Party'
                if issue=='unit': original.stock_items[0]['per']='Box'
                if issue=='excess': original.stock_items[0]['quantity']=2
                with self.assertRaises(HTTPException):
                    await prepare_return_stock(db,doc,normalize_stock_items(suggestion['stock_items'],kind),kind)

    async def test_duplicate_supporting_notes_are_not_guessed(self):
        kind,doc,original,note,db,suggestion=self.fixtures()
        db.execute.side_effect=[NS(scalars=lambda:NS(all=lambda:[original])),NS(scalars=lambda:NS(all=lambda:[])),NS(scalars=lambda:NS(all=lambda:[note,note]))]
        with self.assertRaises(HTTPException):
            await prepare_return_stock(db,doc,normalize_stock_items(suggestion['stock_items'],kind),kind)

    async def test_native_xml_moves_stock_once_with_correct_direction_bill_and_batch(self):
        for customer in (False,True):
            kind,doc,_,_,db,suggestion=self.fixtures(customer)
            rows=await prepare_return_stock(db,doc,normalize_stock_items(suggestion['stock_items'],kind),kind)
            entries=suggestion['entries']
            entries[0]['bill_ref']='INV-1'
            root=ET.fromstring(_build_voucher_xml('Company',kind,date(2026,5,20),'Return',entries,
                stock_items=rows,invoice_subtype='item_invoice',reference='CN-1'))
            self.assertEqual(len(root.findall('.//VOUCHER')),1)
            node=root.find('.//VOUCHER')
            line=node.find('ALLINVENTORYENTRIES.LIST')
            self.assertEqual(line.findtext('ISDEEMEDPOSITIVE'),'Yes' if customer else 'No')
            self.assertEqual(line.findtext('BATCHALLOCATIONS.LIST/GODOWNNAME'),'Main Warehouse')
            self.assertEqual(line.findtext('BATCHALLOCATIONS.LIST/BATCHNAME'),'Primary Batch')
            self.assertEqual(node.findtext('PARTYLEDGERNAME'),'Customer LLC' if customer else 'Supplier LLC')
            self.assertEqual(node.findtext('LEDGERENTRIES.LIST/BILLALLOCATIONS.LIST/NAME'),'INV-1')
            self.assertTrue(verify_stock_readback(node,rows,voucher_type=kind))
            self.assertNotIn(rows[0]['ledger_name'],[n.findtext('LEDGERNAME') for n in node.findall('LEDGERENTRIES.LIST')])
            for path,value in (('BATCHALLOCATIONS.LIST/GODOWNNAME','Wrong Warehouse'),
                               ('BATCHALLOCATIONS.LIST/BATCHNAME','Wrong Batch'),
                               ('BATCHALLOCATIONS.LIST/ACTUALQTY','2 Pcs'),
                               ('ISDEEMEDPOSITIVE','No' if customer else 'Yes')):
                changed=copy.deepcopy(node)
                changed.find('ALLINVENTORYENTRIES.LIST/'+path).text=value
                self.assertFalse(verify_stock_readback(changed,rows,voucher_type=kind))

    async def test_restore_endpoint_preserves_financial_rows_and_requires_draft(self):
        from app.api.v1.vouchers import restore_return_stock
        kind,source,_,_,_,suggestion=self.fixtures()
        source.declared_side='supplier_credit_note'
        v=NS(id='v',tenant_id='firm',client_id='client',document_id='source',status='draft',
             voucher_type=kind,tally_linked_posting=None,stock_items=[],ledger_entries=suggestion['entries'],
             amount=56.7,reference_invoice='INV-1')
        client=NS(name='Own Company',tally_company='Own Company')
        db=NS(execute=AsyncMock(side_effect=[NS(scalar_one_or_none=lambda:v),
            NS(scalar_one_or_none=lambda:source),NS(scalar_one_or_none=lambda:client)]),commit=AsyncMock())
        before=copy.deepcopy(v.ledger_entries)
        with patch('app.api.v1.documents._apply_declared_side',return_value=source.extracted_data), \
             patch('app.services.return_stock.prepare_return_stock',AsyncMock(return_value=[{'name':'Verified valve'}])), \
             patch('app.api.v1.vouchers.audit_log',AsyncMock()), \
             patch('app.api.v1.vouchers._voucher_to_dict',side_effect=lambda row:vars(row)):
            result=await restore_return_stock('v',db,NS(tenant_id='firm',role='ca_admin',email='ca@example.test'))
        self.assertEqual(result['stock_items'],[{'name':'Verified valve'}])
        self.assertEqual(v.ledger_entries,before)
        self.assertEqual(v.status,'draft')
        db.commit.assert_awaited_once()

    async def test_return_quantity_guard_includes_other_return_notes(self):
        from app.api.v1.vouchers import _check_credit_note_reference
        for other_qty,blocked in ((0,False),(78,True)):
            v=NS(id='current',tenant_id='firm',client_id='client',voucher_type='Debit Note',
                 document_id=None,reference_invoice='INV-1',party_name='Supplier',amount=56.7,
                 stock_items=[dict(name='Valve',quantity=3,per='Pcs',unit_price=18,amount=54)])
            original=NS(party_name='Supplier',voucher_type='Purchase',amount=1440,
                        stock_items=[dict(name='Valve',quantity=80,per='Pcs',unit_price=18,amount=1440)])
            other=NS(voucher_type='Debit Note',stock_items=[dict(name='Valve',quantity=other_qty,per='Pcs')])
            db=NS(execute=AsyncMock(side_effect=[NS(scalars=lambda:NS(first=lambda:original)),
                NS(scalar=lambda:0),NS(scalars=lambda:NS(all=lambda:[other] if other_qty else []))]))
            message=await _check_credit_note_reference(db,v)
            self.assertEqual(bool(message),blocked)

    async def test_physical_return_xml_rejects_missing_location(self):
        _,_,_,_,_,suggestion=self.fixtures()
        with self.assertRaises(ValueError):
            _build_voucher_xml('Company','Debit Note',date(2026,5,20),'Return',suggestion['entries'],
                stock_items=normalize_stock_items(suggestion['stock_items'],'Debit Note'),invoice_subtype='item_invoice')
