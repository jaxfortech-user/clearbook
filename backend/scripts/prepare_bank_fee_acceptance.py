"""Create a synthetic bank-fee fixture for the pinned local test-company harness.

Uses the existing isolated validation tenant. Does not contact any provider or
write to Tally. Run from backend after the extended validation has completed.
"""
import json
from pathlib import Path
import pymupdf


def main():
    original = Path("../output/pdf/extended-bookkeeping")
    root = Path("../output/pdf/bank-fee-acceptance")
    if root.exists():
        raise SystemExit("Fixture already exists; preserve its evidence and use the existing run.")
    scope = json.loads((original / "scope.json").read_text())
    assert scope["company"] == "Jaxfor Test Trading LLC"
    assert scope["company_guid"] == "bce7f97b-a37e-46e2-9dd3-6123ef5c659b"
    state = json.loads((original / "database-scope.json").read_text())
    bank = scope["run_id"] + " Operating Bank"
    ref = scope["run_id"] + "-BANKFEE"
    data = dict(document_type="sales_invoice", document_number=ref, document_date="2026-05-02",
                currency="AED", vendor_name="Synthetic Test Bank", buyer_name=scope["company"],
                vendor_trn="100000000000002", buyer_trn="100000000000001",
                subtotal=50, vat_amount=2.5, vat_rate=5, total_amount=52.5,
                line_items=[dict(description="Monthly account fee", amount=50, vat_rate=5)],
                overall_confidence=.98)
    lines = ["SYNTHETIC TEST COPY", "Synthetic Test Bank", "TRN 100000000000002",
             "Tax invoice - bank service fee", ref, "02 May 2026", "ISSUED TO",
             scope["company"], "TRN 100000000000001",
             f"Monthly account fee. Deducted from {bank} on 02 May 2026.",
             "Net AED 50.00", "VAT 5% AED 2.50", "Total AED 52.50"]
    (root / "documents").mkdir(parents=True)
    (root / "raw").mkdir()
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 50), "\n".join(lines), fontsize=10)
        pdf.save(root / "documents" / "bank_fee_heading.pdf")
    def save(name, value):
        (root / name).write_text(json.dumps(value, indent=2), encoding="utf-8")
    save("scope.json", scope)
    save("database-scope.json", {k: state[k] for k in ("tenant_id", "user_id", "client_id")})
    save("cases.json", {"cases": [dict(id="bank_fee_heading", data=data, expect="post")]})
    save("raw/bank_fee_heading.json", {"data": data})
    save("live-order.json", ["bank_fee_heading"])
    save("terms.json", {"bank_fee_heading": dict(input_tax_ledger="Input VAT 5.00%",
         output_tax_ledger="Output VAT 5.00%")})
    print("Created local synthetic bank-fee fixture.")


if __name__ == "__main__":
    main()
