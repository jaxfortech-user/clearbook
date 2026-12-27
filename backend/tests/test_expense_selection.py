import unittest
import xml.etree.ElementTree as ET
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.services.expense_selection import select_service_expense, service_category
from app.services.ai_extraction_service import suggest_voucher_entries


def ledger(name, group="Indirect Expenses"):
    node = ET.Element("LEDGER", NAME=name)
    ET.SubElement(node, "PARENT").text = group
    return node


class ServiceExpenseTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_equipment_requires_unique_live_destination(self):
        nodes=[ledger("Equipment South","Fixed Assets")]
        data,client,gateway,db=self.fixtures(nodes)
        data.update(line_items=[dict(description="Workshop bench / fixed asset")])
        client.tally_setup["catalog"]=dict(company_guid=client.tally_setup["company_guid"],
            company=client.tally_company,ledger_groups={"equipment south":"Fixed Assets"})
        saved=NS(name="Workshop Equipment",tally_name="Equipment South",group="Fixed Assets")
        db.scalars=AsyncMock(return_value=NS(all=lambda:[saved]))
        with patch("app.services.expense_selection.TallyGateway",return_value=gateway):
            chosen=await select_service_expense(db,client,data)
            self.assertEqual(chosen["default_expense_ledger"],"Equipment South")
            nodes.append(ledger("Workshop Equipment","Fixed Assets"))
            with self.assertRaises(HTTPException):
                await select_service_expense(db,client,data)

    async def test_service_without_unit_requires_unique_live_expense(self):
        nodes = [ledger("Facility Rental")]
        data, client, gateway, db = self.fixtures(nodes)
        data.update(expense_type="service", line_items=[dict(description="Facility Rental")])
        with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
            chosen = await select_service_expense(db, client, data)
            self.assertEqual(chosen["default_expense_ledger"], "Facility Rental")
            nodes.append(ledger("Facility Rental", "Fixed Assets"))
            self.assertIs(await select_service_expense(db, client, data), data)
            nodes.pop(0)
            self.assertIs(await select_service_expense(db, client, data), data)

    async def test_nonstock_job_needs_exact_live_account_and_group(self):
        for name, group in (("Office Equipment", "Fixed Assets"), ("Warehouse Rent", "Indirect Expenses"),
                            ("Advertising Expense", "Indirect Expenses")):
            nodes = [ledger(name, "Sundry Debtors")]
            data, client, gateway, db = self.fixtures(nodes)
            data.update(invoice_subtype="item_invoice", line_items=[dict(description=name, unit="Job", quantity=1)])
            with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
                with self.assertRaises(HTTPException):
                    await select_service_expense(db, client, data)
                nodes[:] = [ledger(name, group)]
                chosen = await select_service_expense(db, client, data)
                voucher = suggest_voucher_entries(chosen, own_company="Own Company")
                self.assertEqual(voucher["entries"][0]["ledger_name"], name)
                self.assertEqual(voucher["invoice_subtype"], "accounting_invoice")
                self.assertFalse(voucher["stock_items"])
                data["line_items"][0]["unit"] = "Pcs"
                self.assertIs(await select_service_expense(db, client, data), data)
                db.flush.assert_not_awaited()

    def fixtures(self, nodes=None):
        data = dict(document_type="purchase_invoice", invoice_subtype="accounting_invoice",
                    vendor_name="Bayline Logistics LLC", buyer_name="Own Company", total_amount=630,
                    subtotal=600, vat_amount=30, vat_rate=5,
                    line_items=[dict(description="Warehouse transport and unloading - May", amount=600)])
        client = NS(id="client", tenant_id="firm", tally_company="Own Company", tally_setup={"company_guid": "bound"})
        company = ET.fromstring("<COMPANY><GUID>bound</GUID></COMPANY>")
        ledger_nodes = nodes if nodes is not None else [ledger("Freight & Delivery Expenses")]
        gateway = NS(object=AsyncMock(return_value=company), collection=AsyncMock(
            side_effect=lambda name,entity,fields: ledger_nodes if entity=='Ledger' else []))
        db = NS(execute=AsyncMock(return_value=NS(scalars=lambda:NS(all=lambda:[]))),
                add=lambda row:None, flush=AsyncMock())
        return data, client, gateway, db

    async def test_transport_uses_exact_live_account_and_no_stock(self):
        data, client, gateway, db = self.fixtures()
        with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
            chosen = await select_service_expense(db, client, data)
        result = suggest_voucher_entries(chosen, own_company="Own Company")
        self.assertEqual(result["voucher_type"], "Purchase")
        self.assertEqual(result["stock_items"], [])
        self.assertEqual([(e["ledger_name"],e["amount"],e["is_debit"]) for e in result["entries"]],
                         [("Freight & Delivery Expenses",600,True),("Input VAT 5%",30,True),
                          ("Bayline Logistics LLC",630,False)])
        self.assertNotIn("default_expense_ledger", data)
        self.assertIn("ledgers.tenant_id", str(db.execute.await_args.args[0]))
        db.flush.assert_awaited_once()

    async def test_repair_service_uses_existing_repair_account(self):
        data, client, gateway, db = self.fixtures([ledger("Repairs & Maintenance")])
        data["line_items"] = [dict(description="Air conditioning repair and maintenance", amount=600)]
        with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
            result = await select_service_expense(db, client, data)
        self.assertEqual(result["default_expense_ledger"], "Repairs & Maintenance")

    async def test_ambiguous_or_wrong_group_never_guessed(self):
        for nodes in ([ledger("Transport Costs"),ledger("Freight Expenses")],
                      [ledger("Freight & Delivery Expenses", "Sundry Creditors")]):
            data, client, gateway, db = self.fixtures(nodes)
            with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
                with self.assertRaises(HTTPException) as caught:
                    await select_service_expense(db, client, data)
            self.assertEqual(caught.exception.status_code,422)
            db.flush.assert_not_awaited()

    async def test_absent_account_prepares_definition_without_tally_write(self):
        data, client, gateway, db = self.fixtures([])
        added = []
        db.add = added.append
        with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
            chosen = await select_service_expense(db, client, data)
        self.assertEqual(chosen["default_expense_ledger"], "Freight & Delivery Expenses")
        self.assertEqual((added[0].tally_name, added[0].group),
                         ("Freight & Delivery Expenses", "Indirect Expenses"))
        self.assertEqual(added[0].tenant_id, "firm")
        gateway.object.assert_awaited_once()
        gateway.collection.assert_awaited_once()

    async def test_party_names_do_not_block_any_supported_service_category(self):
        parties = [ledger('Palm Vista Maintenance LLC','Sundry Debtors'),
                   ledger('Supplier Repairs LLC','Sundry Creditors'),
                   ledger('Bayline Transport LLC','Sundry Creditors'),
                   ledger('Courier Company LLC','Sundry Creditors'),
                   ledger('Delivery Vehicle','Fixed Assets')]
        for description,expected in (
            ('Plumbing repairs and scheduled premises maintenance','Repairs & Maintenance'),
            ('Office washroom minor plumbing repair','Repairs & Maintenance'),
            ('Warehouse transport and unloading','Freight & Delivery Expenses'),
            ('Local delivery service','Freight & Delivery Expenses'),
            ('Parcel courier service','Courier Charges')):
            with self.subTest(description=description):
                data,client,gateway,db=self.fixtures(parties)
                data['line_items']=[dict(description=description,amount=600)]
                with patch('app.services.expense_selection.TallyGateway',return_value=gateway):
                    result=await select_service_expense(db,client,data)
                self.assertEqual(result['default_expense_ledger'],expected)
                suggestion=suggest_voucher_entries(result,own_company='Own Company')
                self.assertEqual(suggestion['entries'][0]['ledger_name'],expected)
                self.assertEqual(suggestion['stock_items'],[])

    async def test_existing_expense_matches_despite_unrelated_party_name(self):
        data,client,gateway,db=self.fixtures([
            ledger('Palm Vista Maintenance LLC','Sundry Debtors'),ledger('Repairs & Maintenance')])
        data['line_items']=[dict(description='Scheduled plumbing maintenance',amount=600)]
        with patch('app.services.expense_selection.TallyGateway',return_value=gateway):
            result=await select_service_expense(db,client,data)
        self.assertEqual(result['default_expense_ledger'],'Repairs & Maintenance')

    async def test_expense_subgroups_are_recognised_and_cycles_are_not(self):
        for parent,expected in (('Indirect Expenses','Building Repairs'),('Facilities','Repairs & Maintenance')):
            data,client,gateway,db=self.fixtures()
            data['line_items']=[dict(description='Premises repair',amount=600)]
            groups=[ledger('Facilities',parent)]
            gateway.collection.side_effect=lambda name,entity,fields: (
                [ledger('Building Repairs','Facilities')] if entity=='Ledger' else groups)
            with patch('app.services.expense_selection.TallyGateway',return_value=gateway):
                result=await select_service_expense(db,client,data)
            self.assertEqual(result['default_expense_ledger'],expected)

    async def test_saved_supplier_choice_takes_precedence(self):
        data, client, gateway, db = self.fixtures()
        data["default_expense_ledger"] = "Reviewed Transport"
        with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
            self.assertEqual(await select_service_expense(db, client, data), data)
        gateway.object.assert_not_awaited()

    async def test_live_expense_group_is_preserved_over_chart_default(self):
        data,client,gateway,db=self.fixtures([ledger('Freight & Delivery Expenses','Direct Expenses')])
        row=NS(is_active=True,group='Indirect Expenses')
        db.execute.return_value=NS(scalars=lambda:NS(all=lambda:[row]))
        with patch('app.services.expense_selection.TallyGateway',return_value=gateway):
            result=await select_service_expense(db,client,data)
        self.assertEqual(result['default_expense_ledger'],'Freight & Delivery Expenses')
        self.assertEqual(row.group,'Indirect Expenses')
        db.flush.assert_not_awaited()

    async def test_wrong_company_and_conflicting_chart_block_selection(self):
        for conflict in ("company", "chart"):
            data, client, gateway, db = self.fixtures()
            if conflict == "company":
                client.tally_setup["company_guid"] = "other"
            else:
                db.execute.return_value = NS(scalars=lambda:NS(all=lambda:[
                    NS(is_active=True,group="Sundry Debtors")]))
            with patch("app.services.expense_selection.TallyGateway", return_value=gateway):
                with self.assertRaises(HTTPException) as caught:
                    await select_service_expense(db, client, data)
            self.assertEqual(caught.exception.status_code,409)
            db.flush.assert_not_awaited()

    def test_party_name_does_not_classify_service_or_goods(self):
        self.assertIsNone(service_category(dict(vendor_name="Repair Transport LLC",
            line_items=[dict(description="PVC pipe")],notes="transport delivery")))
        self.assertIsNone(service_category(dict(invoice_subtype="item_invoice",
            line_items=[dict(description="Delivery valve",quantity=5,unit="Pcs")])))

    def test_mixed_and_unknown_services_need_review(self):
        for descriptions in (("Transport service", "Repair service"),
                             ("Transport service", "Consulting"), ("Maintenance and freight",)):
            self.assertIsNone(service_category(dict(line_items=[dict(description=d) for d in descriptions])))
