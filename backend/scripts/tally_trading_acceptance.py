"""Run the trading requirements against an explicitly approved TEST Tally company.

Creates accounting records. Never run against a live client company. Tokens are
read from environment and are never written to the evidence file.
"""
import argparse
import json
import os
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path
import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--test-company", required=True)
    parser.add_argument("--posting-date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--godown", default="Main Location", help="An existing Tally godown for the stock-note smoke test")
    parser.add_argument("--confirm-create-test-records", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.confirm_create_test_records:
        parser.error("Explicit confirmation to create records in a dedicated TEST company is required")
    maker = os.environ["CLEARBOOK_ACCEPTANCE_MAKER_TOKEN"]
    checker = os.environ["CLEARBOOK_ACCEPTANCE_CHECKER_TOKEN"]
    if maker == checker:
        parser.error("Use separate preparer and approver accounts")
    run = f"CB-UAT-{uuid.uuid4().hex[:10]}"
    evidence = {"run_id": run, "company": args.test_company, "client_id": args.client_id, "status": "running", "results": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def persist():
        args.output.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    with httpx.Client(base_url=args.api.rstrip("/") + "/api/v1/", timeout=180) as client:
        def call(method, path, data=None, approve=False):
            reply = client.request(method, path, json=data, headers={"Authorization": f"Bearer {checker if approve else maker}"})
            if reply.status_code >= 400:
                raise RuntimeError(f"{method} {path.split('?')[0]} failed with HTTP {reply.status_code}")
            return reply.json()
        clients = call("GET", "clients/")
        selected = next((c for c in clients if c["id"] == args.client_id), None)
        if not selected or selected.get("tally_company") != args.test_company:
            raise RuntimeError("The client's saved Tally company does not match --test-company")
        persist()
        try:
            parties = []
            for kind in ("customer", "supplier"):
                body = dict(name=f"{run} {kind}", kind=kind, address="UAT Building, Test Street", city="Dubai", country="United Arab Emirates", maintain_billwise=True, credit_days=30)
                p = call("POST", f"parties/{args.client_id}/import", {"rows": [body]})[0]
                p = call("POST", f"parties/{args.client_id}/{p['id']}/sync", approve=True)
                if p["sync_status"] != "verified":
                    raise RuntimeError("Party master was not verified")
                parties.append(p["name"])
            today = args.posting_date
            # Posting date must be allowed by the TEST Tally licence and company.
            for vtype, mode in (("Purchase", "item_invoice"), ("Sales", "accounting_invoice"), ("Sales", "item_invoice"), ("Purchase", "accounting_invoice"), ("Purchase", "as_voucher"), ("Receipt", None), ("Payment", None)):
                label = f"{vtype}-{mode or 'cash'}"
                ref = f"{run}-{label}"
                sales = vtype == "Sales"
                party = parties[0 if vtype in ("Sales", "Receipt") else 1]
                if vtype in ("Sales", "Purchase"):
                    ledger = "Sales Account" if sales else "Purchase Account"
                    entries = [dict(ledger_name=party, is_debit=sales, amount=315, bill_ref=ref), dict(ledger_name=ledger, is_debit=not sales, amount=300), dict(ledger_name="Output VAT 5%" if sales else "Input VAT 5%", is_debit=not sales, amount=15)]
                else:
                    entries = [dict(ledger_name=party, is_debit=vtype == "Payment", amount=100), dict(ledger_name="Cash", is_debit=vtype == "Receipt", amount=100)]
                record_date = today - timedelta(days=7) if vtype == "Purchase" and mode == "item_invoice" else today
                v = call("POST", "vouchers/", dict(client_id=args.client_id, voucher_type=vtype, voucher_date=record_date.isoformat(), party_name=party, narration=ref, amount=315 if mode else 100, tax_amount=15 if mode else 0, ledger_entries=entries))
                row = {"scenario": label, "voucher_id": v["id"], "status": "created"}
                evidence["results"].append(row); persist()
                if mode:
                    notes = []
                    if mode == "item_invoice":
                        count = 3 if sales else 2
                        notes = [dict(**{("delivery_note_no" if sales else "receipt_note_no"): f"{ref}-{'DN' if sales else 'RN'}{n}"},
                            date=(record_date-timedelta(days=count-n)).isoformat(), dispatch_doc_no=f"{ref}-DSP{n}",
                            destination="Dubai", dispatched_through="Road", carrier_name="UAT Carrier", bill_of_lading_no=f"{ref}-LR{n}",
                            bill_of_lading_date=(record_date-timedelta(days=count-n)).isoformat(), motor_vehicle_no=f"UAT-CAR-{n}",
                            consignee_name=party if sales else selected["name"], consignee_address=f"UAT Site {n}, Dubai", consignee_state="Dubai", consignee_country="United Arab Emirates",
                            allocations=[dict(stock_line_index=0,quantity=10 if sales else 15,godown=args.godown,batch="Primary Batch")]) for n in range(1,count+1)]
                    stock = [dict(name=f"{run} Test Item", quantity=30, unit_price=10, per="Pcs", amount=300, ledger_name=ledger)] if mode == "item_invoice" else []
                    call("PUT", f"vouchers/{v['id']}/trading-details", dict(expected_updated_at=v["updated_at"], amount=315, tax_amount=15, invoice_subtype=mode, stock_items=stock,
                        delivery_notes=notes if sales else [], receipt_notes=[] if sales else notes,
                        logistics_mode="linked_notes" if notes else "references_only", party_address="UAT Building, Dubai"))
                    if notes:
                        row["reviewed_plan"] = call("GET", f"vouchers/{v['id']}/logistics-plan")
                call("POST", f"vouchers/{v['id']}/submit")
                call("POST", f"vouchers/{v['id']}/approve", {}, approve=True)
                from urllib.parse import urlencode
                posted = call("POST", f"vouchers/{v['id']}/post-to-tally?" + urlencode({"tally_company": args.test_company}), approve=True)
                current = call("GET", f"vouchers/{v['id']}")
                row.update(status=current.get("raw_status", current["status"]), verification=current.get("tally_verification"))
                persist()
                if not current.get("tally_verified_at") or not posted.get("success"):
                    raise RuntimeError(f"{label} did not pass live Tally read-back; inspect the recorded voucher before retrying")
                if mode == "item_invoice":
                    before = current.get("tally_linked_posting")
                    recovered = call("POST", f"vouchers/{v['id']}/post-to-tally?" + urlencode({"tally_company": args.test_company, "repost": "true"}), approve=True)
                    after = call("GET", f"vouchers/{v['id']}").get("tally_linked_posting")
                    if not recovered.get("verified") or {k:s.get("verification",{}).get("tally_master_id") for k,s in before["steps"].items()} != {k:s.get("verification",{}).get("tally_master_id") for k,s in after["steps"].items()}:
                        raise RuntimeError("Idempotent recovery did not retain the same native note/invoice identities")
                    row["idempotent_recovery"] = "same_native_identities_verified"
                    persist()
            evidence["status"] = "voucher_and_linked_stock_scenarios_passed_independent_review_required"
            evidence["remaining_gates"] = ["Independent stock/financial reconciliation", "Bank and native-screen review", "Fault-injection recovery against the test connector"]
        except Exception as exc:
            evidence["status"] = "failed_review_before_retry"
            evidence["error"] = str(exc)
            persist()
            raise
        finally:
            persist()
    print(f"Acceptance evidence saved to {args.output}. Complete bank and visual checks before sign-off.")


if __name__ == "__main__":
    main()
