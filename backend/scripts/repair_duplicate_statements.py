"""Guarded, auditable archival of exact duplicate statement uploads.

Can run through `docker exec -i clearbook_api python - ... < this_file` on the
old API image. No new schema, package, or Tally mutation is needed.
"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
from decimal import Decimal
import json
import uuid
from copy import deepcopy
from sqlalchemy import text
from app.core.database import AsyncSessionLocal


def transaction_key(row):
    return (str(row["transaction_date"]), " ".join((row["description"] or "").split()).casefold(),
            (row["reference"] or "").strip().casefold(),
            str(Decimal(str(row["debit"] or 0)).normalize()), str(Decimal(str(row["credit"] or 0)).normalize()),
            str(Decimal(str(row["balance"])).normalize()) if row["balance"] is not None else None)


def clear_invoice_links(rows, vouchers):
    """Prepare removal of unsupported invoice-to-bank links, never voucher changes."""
    adjusted = deepcopy(rows)
    cleared = []
    for rec_id, transactions in adjusted.items():
        for row in transactions:
            if not row["is_matched"]:
                continue
            voucher = vouchers.get(row["suggested_voucher_id"])
            if not voucher:
                raise ValueError("A matched voucher cannot be found; review required")
            kind = (voucher["voucher_type"] or "").strip().lower()
            if kind in {"purchase", "sales", "purchase_invoice", "sales_invoice", "credit note", "debit note", "credit_note", "debit_note"}:
                cleared.append({"statement_id": rec_id, "transaction_id": row["id"], "reference": row["reference"], "voucher_id": row["suggested_voucher_id"], "voucher_type": voucher["voucher_type"]})
                row.update(is_matched=False, tally_ref=None, suggested_voucher_id=None, suggested_voucher_ref=None)
            elif kind not in {"payment", "receipt"}:
                raise ValueError("Unsupported bank voucher type requires individual review")
            elif kind != ("payment" if Decimal(str(row["debit"] or 0)) > 0 else "receipt"):
                raise ValueError("A Payment/Receipt direction conflict requires individual review")
    return adjusted, cleared


def validate(keep, copies, rows, allow_unmatched=False):
    if keep["status"] == "archived":
        raise ValueError("The retained statement is archived")
    canonical = {transaction_key(r): r for r in rows[keep["id"]]}
    if not canonical or len(canonical) != len(rows[keep["id"]]):
        raise ValueError("The retained statement has empty or ambiguous transaction lines")
    if not allow_unmatched and any(not row["is_matched"] or not row["suggested_voucher_id"] for row in canonical.values()):
        raise ValueError("The retained statement must have every line matched before archiving copies")
    header = ("tenant_id", "client_id", "bank_account", "period_start", "period_end", "opening_balance", "statement_balance")
    for copy in copies:
        if copy["status"] == "completed":
            raise ValueError("A completed reconciliation requires explicit CA review before archival")
        if any(copy[k] != keep[k] for k in header):
            raise ValueError("Statement headers or balances differ; no records changed")
        if Counter(map(transaction_key, rows[copy["id"]])) != Counter(map(transaction_key, rows[keep["id"]])):
            raise ValueError("Statement transactions differ; no records changed")
        for row in rows[copy["id"]]:
            retained = canonical[transaction_key(row)]
            if row["is_matched"] and (not retained["is_matched"] or row["suggested_voucher_id"] != retained["suggested_voucher_id"]):
                raise ValueError(json.dumps({"reason": "Conflicting voucher matches require review; nothing changed", "reference": row["reference"], "retained_voucher": retained["suggested_voucher_id"], "copy_voucher": row["suggested_voucher_id"], "copy_statement": copy["id"]}))


async def main(args):
    ids = [str(uuid.UUID(value)) for value in [args.keep, *args.archive]]
    if len(set(ids)) != len(ids):
        raise ValueError("Specify distinct retained and archived statement IDs")
    async with AsyncSessionLocal() as db:
        async with db.begin():
            # Exclude concurrent writes while comparing and archiving this snapshot.
            await db.execute(text("LOCK TABLE bank_reconciliations, bank_transactions IN SHARE ROW EXCLUSIVE MODE"))
            records, rows = {}, {}
            for rec_id in ids:
                rec = (await db.execute(text("SELECT * FROM bank_reconciliations WHERE id=:id"), {"id": rec_id})).mappings().one()
                records[rec_id] = dict(rec)
                rows[rec_id] = [dict(r) for r in (await db.execute(text("SELECT * FROM bank_transactions WHERE reconciliation_id=:id ORDER BY id"), {"id": rec_id})).mappings()]
            keep, copies = records[ids[0]], [records[i] for i in ids[1:]]
            adjusted, cleared = rows, []
            if args.clear_invoice_links:
                vouchers = {}
                for voucher_id in {r["suggested_voucher_id"] for group in rows.values() for r in group if r["is_matched"]}:
                    voucher = (await db.execute(text("SELECT id, voucher_type, tenant_id, client_id FROM vouchers WHERE id=:id FOR SHARE"), {"id": voucher_id})).mappings().one()
                    if voucher["tenant_id"] != keep["tenant_id"] or voucher["client_id"] != keep["client_id"]:
                        raise ValueError("Cross-client bank match requires individual review")
                    vouchers[voucher_id] = dict(voucher)
                adjusted, cleared = clear_invoice_links(rows, vouchers)
                if cleared and keep["status"] == "completed":
                    raise ValueError("Reopen the completed retained reconciliation through CA review first")
            validate(keep, copies, adjusted, allow_unmatched=args.clear_invoice_links)
            if not args.apply:
                print(json.dumps({"status": "validated_preview", "keep": args.keep, "archive": args.archive, "invoice_links_to_clear": cleared, "transaction_rows_preserved": sum(len(rows[c["id"]]) for c in copies)}, indent=2))
                return
            keeper_cleared = [item for item in cleared if item["statement_id"] == args.keep]
            if keeper_cleared:
                snapshot = json.loads(json.dumps({"before_statement": keep, "before_transactions": rows[args.keep], "cleared_invoice_links": keeper_cleared}, default=str))
                await db.execute(text("INSERT INTO audit_logs (id, tenant_id, entity_type, entity_id, action, actor, client_id, details, created_at) VALUES (:id,:tenant,'bank_reconciliation',:entity,'invalid_bank_invoice_links_cleared',:actor,:client,CAST(:details AS JSON),:created)"), {"id": str(uuid.uuid4()), "tenant": keep["tenant_id"], "entity": keep["id"], "actor": args.actor, "client": keep["client_id"], "details": json.dumps(snapshot), "created": datetime.utcnow()})
                for item in keeper_cleared:
                    await db.execute(text("UPDATE bank_transactions SET is_matched=false, tally_ref=NULL, suggested_voucher_id=NULL, suggested_voucher_ref=NULL WHERE id=:id AND reconciliation_id=:rec"), {"id": item["transaction_id"], "rec": args.keep})
                await db.execute(text("UPDATE bank_reconciliations SET status='in_progress', updated_at=:now WHERE id=:id"), {"id": args.keep, "now": datetime.utcnow()})
            for copy in copies:
                if copy["status"] == "archived":
                    continue
                snapshot = json.loads(json.dumps({"retained_statement": args.keep, "before_statement": copy, "before_transactions": rows[copy["id"]]}, default=str))
                await db.execute(text("INSERT INTO audit_logs (id, tenant_id, entity_type, entity_id, action, actor, client_id, details, created_at) VALUES (:id,:tenant,'bank_reconciliation',:entity,'duplicate_statement_archived',:actor,:client,CAST(:details AS JSON),:created)"), {"id": str(uuid.uuid4()), "tenant": copy["tenant_id"], "entity": copy["id"], "actor": args.actor, "client": copy["client_id"], "details": json.dumps(snapshot), "created": datetime.utcnow()})
                await db.execute(text("UPDATE bank_transactions SET is_matched=false, tally_ref=NULL, suggested_voucher_id=NULL, suggested_voucher_ref=NULL WHERE reconciliation_id=:id"), {"id": copy["id"]})
                await db.execute(text("UPDATE bank_reconciliations SET status='archived', notes=COALESCE(notes,'') || :note, updated_at=:now WHERE id=:id"), {"id": copy["id"], "note": f"\nDuplicate upload superseded by {args.keep}; original matches preserved in audit trail.", "now": datetime.utcnow()})
        print(json.dumps({"status": "archived_duplicates", "retained": args.keep, "archived": args.archive, "invalid_invoice_links_cleared": cleared, "remaining_unmatched_references": [r["reference"] for r in adjusted[args.keep] if not r["is_matched"]], "vouchers_changed": 0, "transactions_deleted": 0}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", required=True)
    parser.add_argument("--archive", nargs="+", required=True)
    parser.add_argument("--actor", default="ec2-manual-release")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--clear-invoice-links", action="store_true", help="Audit and clear Purchase/Sales/Credit/Debit Note bank links, preserving the vouchers")
    asyncio.run(main(parser.parse_args()))
