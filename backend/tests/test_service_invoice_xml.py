"""Service invoices must carry native accounting rows in invoice view."""
import unittest
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET
from app.api.v1.tally import _build_voucher_xml


class ServiceInvoiceXMLTests(unittest.TestCase):
    def build(self, kind="Purchase", subtype="accounting_invoice", entries=None):
        entries = entries or [
            dict(ledger_name="Freight & Delivery Expenses",is_debit=True,amount=600,cost_centre="Warehouse"),
            dict(ledger_name="Input VAT 5%",is_debit=True,amount=30),
            dict(ledger_name="Bayline Logistics LLC",is_debit=False,amount=630,bill_ref="BL-2605-301")]
        return ET.fromstring(_build_voucher_xml("Company",kind,date(2026,5,15),"Service invoice",entries,
                                               invoice_subtype=subtype,reference="BL-2605-301")).find('.//VOUCHER')

    def test_service_purchase_has_native_entries_and_correct_party(self):
        node=self.build()
        self.assertEqual(node.get('OBJVIEW'),'Invoice Voucher View')
        self.assertEqual(node.findtext('ISINVOICE'),'Yes')
        self.assertEqual(node.findtext('PERSISTEDVIEW'),'Invoice Voucher View')
        self.assertEqual(node.findtext('PARTYLEDGERNAME'),'Bayline Logistics LLC')
        self.assertEqual(node.findall('ALLLEDGERENTRIES.LIST'),[])
        rows=node.findall('LEDGERENTRIES.LIST')
        self.assertEqual(len(rows),3)
        self.assertEqual([Decimal(r.findtext('AMOUNT')) for r in rows],[-600,-30,630])
        self.assertEqual(sum(Decimal(r.findtext('AMOUNT')) for r in rows),0)
        self.assertEqual([r.findtext('ISPARTYLEDGER') for r in rows],['No','No','Yes'])
        self.assertEqual(rows[2].findtext('BILLALLOCATIONS.LIST/NAME'),'BL-2605-301')
        self.assertEqual(rows[2].findtext('BILLALLOCATIONS.LIST/BILLTYPE'),'New Ref')
        self.assertEqual(rows[0].findtext('.//COSTCENTREALLOCATIONS.LIST/NAME'),'Warehouse')
        self.assertEqual(rows[0].findtext('.//COSTCENTREALLOCATIONS.LIST/AMOUNT'),'-600.00')
        self.assertEqual(node.findall('ALLINVENTORYENTRIES.LIST'),[])

    def test_party_is_found_even_when_tax_precedes_it(self):
        for kind,party_debit in (('Sales',True),('Purchase',False),('Credit Note',False),('Debit Note',True)):
            with self.subTest(kind=kind):
                node=self.build(kind,entries=[
                    dict(ledger_name='Tax',is_debit=not party_debit,amount=30),
                    dict(ledger_name='Party',is_debit=party_debit,amount=630,bill_ref='INV-1'),
                    dict(ledger_name='Service',is_debit=not party_debit,amount=600)])
                self.assertEqual(node.findtext('PARTYLEDGERNAME'),'Party')
                self.assertEqual([r.findtext('LEDGERNAME') for r in node.findall('LEDGERENTRIES.LIST')
                                  if r.findtext('ISPARTYLEDGER')=='Yes'],['Party'])
                bill=node.find('LEDGERENTRIES.LIST/BILLALLOCATIONS.LIST')
                self.assertEqual(bill.findtext('BILLTYPE'),'Agst Ref' if 'Note' in kind else 'New Ref')

    def test_as_voucher_and_settlements_keep_existing_format(self):
        for kind,subtype in (('Purchase','as_voucher'),('Receipt','accounting_invoice'),
                             ('Payment','accounting_invoice')):
            node=self.build(kind,subtype)
            self.assertEqual(node.get('OBJVIEW'),'Accounting Voucher View')
            self.assertNotEqual(node.findtext('ISINVOICE'),'Yes')
            self.assertEqual(len(node.findall('ALLLEDGERENTRIES.LIST')),3)
            self.assertEqual(node.findall('LEDGERENTRIES.LIST'),[])
