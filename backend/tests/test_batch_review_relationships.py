from types import SimpleNamespace
import unittest

from app.services.batch_review import analyze_batch


def document(identity, document_type, data, side=None):
    return SimpleNamespace(id=identity, file_name=f"{identity}.pdf", document_type=document_type,
                           declared_side=side, extracted_data=data)


class BatchRelationshipTests(unittest.TestCase):
    def test_supplier_payment_allocation_matches_purchase_invoice_counterparty(self):
        invoice = document("PI-1", "purchase_invoice", {
            "invoice_number": "PI-1", "vendor_name": "Falcon Bridge Components LLC",
            "buyer_name": "Copper Dune Workshop Supplies LLC", "total_amount": 1680,
            "currency": "AED", "line_items": [{"item_code": "CD-C40", "quantity": 20, "unit": "Pcs"}],
        }, "supplier_invoice")
        payment = document("PAY-1", "payment_voucher", {
            "document_number": "PAY-1", "vendor_name": "Falcon Bridge Components LLC",
            "buyer_name": "Copper Dune Workshop Supplies LLC", "total_amount": 1000,
            "currency": "AED", "settlement_allocations": [{"reference": "PI-1", "amount": 1000}],
        }, "our_payment_voucher")

        result = analyze_batch([invoice, payment])
        link = next(row for row in result["relationships"] if row["kind"] == "settlement_invoice")
        self.assertEqual(link["status"], "candidate")
        self.assertNotIn("Party or transaction side differs", link["reasons"])
        self.assertTrue(any(row["code"] == "invoice_settlement" and "payments 1000.00" in row["message"]
                            for row in result["findings"]))
        self.assertLessEqual(len(link["evidence"]), 32)

    def test_customer_receipt_uses_external_party_field_from_voucher_layout(self):
        invoice = document("SI-1", "sales_invoice", {
            "invoice_number": "SI-1", "vendor_name": "Copper Dune Workshop Supplies LLC",
            "buyer_name": "North Dune Facilities LLC", "total_amount": 672,
            "currency": "AED",
        }, "our_sales_invoice")
        receipt = document("REC-1", "receipt", {
            "document_number": "REC-1", "vendor_name": "North Dune Facilities LLC",
            "buyer_name": "Copper Dune Workshop Supplies LLC", "total_amount": 400,
            "currency": "AED", "settlement_allocations": [{"reference": "SI-1", "amount": 400}],
        }, "our_receipt_voucher")

        result = analyze_batch([invoice, receipt])
        link = next(row for row in result["relationships"] if row["kind"] == "settlement_invoice")
        self.assertNotEqual(link["status"], "conflict")
        self.assertNotIn("Party or transaction side differs", link["reasons"])
        self.assertFalse(any(row["code"] == "supporting_invoice_missing" and
                             row["document"]["id"] == "REC-1" for row in result["findings"]))

    def test_customer_return_note_links_to_customer_credit_note_across_reversed_columns(self):
        returned = document("CRN-1", "customer_return_note", {
            "document_number": "CRN-1", "related_invoice_number": "SI-1",
            "vendor_name": "North Dune Facilities LLC", "buyer_name": "Copper Dune Workshop Supplies LLC",
            "line_items": [{"item_code": "CD-C40", "quantity": 1, "unit": "Pcs"}],
        })
        credit = document("CN-1", "credit_note", {
            "document_number": "CN-1", "related_invoice_number": "SI-1",
            "vendor_name": "Copper Dune Workshop Supplies LLC", "buyer_name": "North Dune Facilities LLC",
            "total_amount": 68.25, "currency": "AED",
            "line_items": [{"item_code": "CD-C40", "quantity": 1, "unit": "Pcs"}],
        })

        result = analyze_batch([returned, credit])
        link = next(row for row in result["relationships"] if row["kind"] == "return_credit")
        self.assertNotEqual(link["status"], "conflict")
        self.assertNotIn("Party or transaction side differs", link["reasons"])

    def test_supplier_return_links_use_names_when_extracted_trns_are_invalid(self):
        returned = document("SRN-1", "supplier_return_note", {
            "document_number": "SRN-1", "related_invoice_number": "PI-1",
            "vendor_name": "Copper Dune Workshop Supplies LLC", "buyer_name": "Falcon Bridge Components LLC",
            "vendor_trn": "100000000004728", "buyer_trn": "1000000000000002",
            "trn_review": [{"field": "vendor_trn"}, {"field": "buyer_trn"}],
            "intelligence": {"fields": [{"field": "vendor_trn", "strength": 0},
                                           {"field": "buyer_trn", "strength": 0}]},
            "line_items": [{"item_code": "CD-C40", "quantity": 2, "unit": "Pcs"}],
        })
        credit = document("SCN-1", "credit_note", {
            "document_number": "SCN-1", "related_invoice_number": "PI-1",
            "vendor_name": "Falcon Bridge Components LLC", "buyer_name": "Copper Dune Workshop Supplies LLC",
            "vendor_trn": "100000000000002", "buyer_trn": "100000000004728",
            "total_amount": 84, "currency": "AED",
            "line_items": [{"item_code": "CD-C40", "quantity": 2, "unit": "Pcs"}],
        })
        invoice = document("PI-1", "purchase_invoice", {
            "invoice_number": "PI-1", "vendor_name": "Falcon Bridge Components LLC",
            "buyer_name": "Copper Dune Workshop Supplies LLC", "total_amount": 1680,
            "currency": "AED", "line_items": [{"item_code": "CD-C40", "quantity": 20, "unit": "Pcs"}],
        }, "supplier_invoice")

        result = analyze_batch([returned, credit, invoice])
        for kind in ("return_credit", "supplier_return_note_invoice"):
            link = next(row for row in result["relationships"] if row["kind"] == kind)
            self.assertNotEqual(link["status"], "conflict")
        self.assertFalse(any(row["code"] == "supporting_invoice_missing" and
                             row["document"]["id"] == "SRN-1" for row in result["findings"]))

    def test_supplier_credit_after_full_payment_is_reported_as_credit_balance(self):
        invoice = document("PI-1", "purchase_invoice", {
            "invoice_number": "PI-1", "vendor_name": "Falcon Bridge Components LLC",
            "buyer_name": "Copper Dune Workshop Supplies LLC", "total_amount": 1680,
            "currency": "AED",
        }, "supplier_invoice")
        payment = document("PAY-1", "payment_voucher", {
            "document_number": "PAY-1", "vendor_name": "Falcon Bridge Components LLC",
            "buyer_name": "Copper Dune Workshop Supplies LLC", "total_amount": 1680,
            "currency": "AED", "settlement_allocations": [{"reference": "PI-1", "amount": 1680}],
        }, "our_payment_voucher")
        credit = document("SCN-1", "supplier_credit_note", {
            "document_number": "SCN-1", "related_invoice_number": "PI-1",
            "vendor_name": "Falcon Bridge Components LLC", "total_amount": 84, "currency": "AED",
        })

        result = analyze_batch([invoice, payment, credit])
        settlement = next(row for row in result["findings"] if row["code"] == "invoice_settlement")
        self.assertEqual(settlement["status"], "credit_balance")
        self.assertIn("Credit balance 84.00", settlement["message"])


if __name__ == "__main__":
    unittest.main()
