"""Upgrade untouched, generated settlement narration before draft approval."""
from app.services.ai_extraction_service import _build_narration


def corrected_draft_narration(voucher, source):
    kind = {"Receipt": "receipt", "Payment": "payment_voucher"}.get(voucher.voucher_type)
    if voucher.status != "draft" or not kind or source.get("document_type") != kind:
        return None
    # Recognise the old template exactly; never replace custom narration.
    parts = ["Receipt" if kind == "receipt" else "Document"]
    number = source.get("document_number") or source.get("invoice_number")
    dated = source.get("document_date") or source.get("invoice_date")
    if number:
        parts.append(f"#{number}")
    if source.get("vendor_name"):
        parts.append(f"from {source['vendor_name']}")
    elif source.get("buyer_name"):
        parts.append(f"to {source['buyer_name']}")
    if dated:
        parts.append(f"dated {dated}")
    if voucher.narration != " ".join(parts):
        return None
    party = source.get("buyer_name" if kind == "receipt" else "vendor_name")
    # The source party must still agree with the financial rows being approved.
    if not party or not any(e.get("ledger_name") == party and
                            e.get("is_debit") is (kind == "payment_voucher")
                            for e in (voucher.ledger_entries or [])):
        return None
    narration = _build_narration({**source, "settles_invoice_number": voucher.bill_ref or
                                  source.get("settles_invoice_number")})
    return narration if narration != voucher.narration else None
