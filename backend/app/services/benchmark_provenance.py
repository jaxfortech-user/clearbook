"""Record only a content commitment. Never store a second copy of extracted PII."""
import hashlib
import json


def extraction_digest(doc):
    payload = [doc.tenant_id, doc.client_id, doc.id, doc.content_hash, doc.document_type, doc.extracted_data]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def proposal_digest(voucher):
    payload = [voucher.tenant_id, voucher.client_id, voucher.document_id, voucher.id,
               voucher.voucher_type, str(voucher.voucher_date), voucher.currency, voucher.ledger_entries]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()
