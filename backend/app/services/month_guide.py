"""The bookkeeper's side of a month: what may be missing, and each stop explained in plain words.

Read-only over documents and entries. It reports gaps it can see and asks about the ones it cannot.
It never says a month is complete, and an answer here never approves, corrects or posts anything.
"""
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import re

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.bank_reconciliation import BankReconciliation
from app.models.document import Document
from app.models.month_note import MonthNote
from app.models.voucher import Voucher

SUPPORT = {"delivery_note", "receipt_note", "grn", "purchase_order", "supplier_return_note", "customer_return_note", "supporting_file"}
GROUPS = {"supplier_invoice": "Supplier bills", "our_sales_invoice": "Sales invoices", "our_receipt_voucher": "Receipts",
          "our_payment_voucher": "Payments", "cash_payment_voucher": "Payments", "our_credit_note": "Credit notes to customers",
          "supplier_credit_note": "Credit notes from suppliers", "journal_voucher": "Journals",
          "contra_voucher": "Bank and cash transfers", "bank_charges_voucher": "Bank charges",
          "bank_interest_received_voucher": "Bank interest"}
KINDS = {"receipt": "our_receipt_voucher", "payment_voucher": "our_payment_voucher", "journal_voucher": "journal_voucher",
         "contra_voucher": "contra_voucher", "bank_charges_voucher": "bank_charges_voucher"}
# Only numbers this company gives out itself. A supplier's own numbering says nothing about our file.
OWN = ("our_sales_invoice", "our_receipt_voucher", "our_payment_voucher", "cash_payment_voucher", "our_credit_note",
       "journal_voucher", "contra_voucher")
SETTLES = {"our_receipt_voucher": "a receipt", "our_payment_voucher": "a payment", "cash_payment_voucher": "a payment",
           "our_credit_note": "a credit note", "supplier_credit_note": "a credit note"}
LABELS = {"document_number": "Document number", "document_date": "Document date", "invoice_number": "Document number",
          "invoice_date": "Document date", "due_date": "Due date", "subtotal": "Amount before VAT", "vat_amount": "VAT amount",
          "total_amount": "Total including VAT", "currency": "Currency", "vat_rate": "VAT rate (%)",
          "vendor_name": "Seller name", "vendor_trn": "Seller tax number (TRN)", "buyer_name": "Customer name",
          "buyer_trn": "Customer tax number (TRN)", "settles_invoice_number": "Invoice being settled",
          "reference_invoice_number": "Original invoice number", "purchase_order_number": "Purchase order number",
          "payment_reference": "Payment reference", "delivery_note_number": "Delivery note number",
          "receipt_note_number": "Goods receipt number"}
COLUMNS = {"description": "description", "quantity": "quantity", "unit": "unit", "unit_price": "price", "amount": "amount",
           "discount_amount": "discount", "vat_rate": "VAT rate", "sku": "item code", "item_code": "item code", "per": "unit"}
ALIASES = {"document_number": "invoice_number", "document_date": "invoice_date"}
TOTALS = ("subtotal", "vat_amount", "total_amount")

# Matched against the check's own message, most specific first: (text, title, why, fields to show).
PLAIN = (
    ("is not linked to it", "Which invoice does this money settle?",
     "The page names an invoice, but Jaxfor cannot match it to exactly one uploaded invoice of this party for this amount. "
     "Check that the invoice is uploaded, then choose it on the document.", ()),
    ("more than one entry exists", "Did this document go in twice?",
     "Jaxfor made more than one entry from it. Only one may be posted.", ()),
    ("could not be read", "Can you upload a clearer copy?",
     "Jaxfor could not read this file. Open it to see whether it is blank, damaged or locked, then upload it again.", ()),
    ("did not cover every page", "Can you upload this document again?",
     "Jaxfor could not read every page, so something may be missing from the entry.", ()),
    ("needs a field review", "Did Jaxfor read this document correctly?",
     "Some details were hard to read. Compare them with the document. Correct what is wrong, or confirm they match.", None),
    ("trn", "Is the tax number right?",
     "A UAE tax number (TRN) has exactly 15 digits. Compare each one with the document.", ("vendor_trn", "buyer_trn")),
    ("separate invoices", "Is there more than one invoice in this file?",
     "Each invoice needs its own entry. Open the document to split it.", ()),
    ("document date", "What is the date on this document?",
     "The date decides which month the entry belongs to.", ("document_date",)),
    ("accounting period is locked", "Does this belong to a closed month?",
     "That month is locked, so nothing can be added to it. Your CA decides whether to reopen it.", ()),
    ("vat rate", "Is the VAT on this document right?",
     "The VAT rate does not agree with the VAT amount. Check the figures on the document.", TOTALS),
    ("the proposed vat differs", "Is the VAT on this document right?",
     "The VAT in the entry is not the VAT on the document.", TOTALS),
    ("net amount plus vat", "Do these amounts add up?",
     "The amount before VAT plus the VAT should equal the total.", TOTALS),
    ("source tax", "Is the VAT on this document right?",
     "The VAT does not agree with this company's rate. Check the figures on the document.", TOTALS),
    ("proposed total differs", "Is the total right?", "The entry and the document show different totals.", TOTALS),
    ("do not reconcile", "Do these amounts add up?", "The two sides of the entry are not equal.", TOTALS),
    ("original invoice reference", "Which invoice is this for?",
     "Jaxfor needs the number of this document and of the invoice it changes.", ("document_number", "reference_invoice_number")),
    ("document number", "What is the number on this document?",
     "The number keeps the same document from being posted twice.", ("document_number",)),
    ("verified original invoice or opening bill", "Which invoice does this settle?",
     "Jaxfor cannot find that invoice for this customer or supplier. It may not be uploaded, or the number may be wrong.",
     ("settles_invoice_number",)),
    ("exceeds the verified outstanding", "Is this more than what is owed?",
     "The amount is higher than what is left on the invoice. Check the invoice number and the amount.",
     ("settles_invoice_number", "total_amount")),
    ("are more than the invoice", "Is this more than what is owed?",
     "The amounts for this invoice add up to more than its total. Check the invoice number and the amount.",
     ("settles_invoice_number", "total_amount")),
    ("already contains this reference", "Is this already in Tally?",
     "Tally has an entry with the same number for the same customer or supplier. Do not post it twice.", ()),
    ("another active voucher uses", "Did this document go in twice?",
     "Another entry has the same number for the same customer or supplier.", ("document_number",)),
    ("supporting return note", "Do you have the note for the returned goods?",
     "The credit note names a return note. Upload it, or check the number.", ()),
    ("choose the correct expense ledger", "What was this money spent on?",
     "Jaxfor could not tell which expense account fits this bill.", ()),
    ("role or voucher direction", "Did this company buy or sell here?",
     "Jaxfor could not tell which side of the document this company is on.", ()),
    ("company role needs review", "What kind of document is this?",
     "Jaxfor could not tell what the document is, or which side this company is on.", ()),
    ("foreign currency", "Is this in another currency?",
     "Jaxfor posts AED only for now. Your CA needs to handle this one.", ("currency",)),
    ("missing stock", "Is there enough stock for this sale?",
     "This sale would take out more than Tally has. A purchase or goods receipt may be missing.", ()),
    ("it waits for", "Is an earlier document missing?",
     "This entry depends on another one that is not ready or not uploaded.", ()),
    ("it needs a purchase", "Is an earlier purchase missing?",
     "The goods must come in before they can go out. The purchase for them is not ready.", ()),
)


def norm(value):
    return re.sub(r"\s+", "", str(value or "")).casefold()


def side_of(doc, data):
    return doc.declared_side or data.get("verified_declared_side") or KINDS.get(str(data.get("document_type") or "").lower())


def shown_fields(data, names):
    """Current readings a person can compare and correct here. Anything else opens in the full editor."""
    lines, rows = data.get("line_items") or [], []
    for name in names:
        name = str(name)
        if found := re.fullmatch(r"line_items\.(\d+)\.(\w+)", name):
            index, column = int(found[1]), found[2]
            if column in COLUMNS and index < len(lines) and isinstance(lines[index], dict):
                rows.append(dict(name=name, label=f"Line {index + 1} {COLUMNS[column]}", value=lines[index].get(column)))
        elif name in LABELS:
            field = ALIASES.get(name, name)
            value = data.get(name) if data.get(name) not in (None, "") else data.get(field)
            if all(r["name"] != field for r in rows):
                rows.append(dict(name=field, label=LABELS[name], value=value))
    return [dict(r, value="" if r["value"] is None else str(r["value"])) for r in rows]


def explain(doc, issue):
    """Plain title and reason for one stop, with the few readings that can settle it."""
    from app.services.accounting_pipeline import source_fingerprint
    from app.services.decision_engine import field_review
    data, message = doc.extracted_data or {}, issue["message"]
    title = why = None
    names, confirm = (), False
    for text, plain_title, reason, fields in PLAIN:
        if text in message.casefold():
            title, why, names = plain_title, reason, fields
            break
    if title and names is None:
        names, confirm = field_review(data)[1], True
    elif not title and issue.get("fields"):
        names = issue["fields"]
    if names == ("vendor_trn", "buyer_trn"):
        flagged = [f.get("field") for f in data.get("trn_review") or [] if isinstance(f, dict)]
        names = [n for n in names if n in flagged] or [n for n in names if data.get(n)]
    # Shared sources are corrected in their first company.
    rows = [] if doc.source_document_id or doc.status == "failed" else shown_fields(data, names)
    return dict(title=title, why=why, fields=rows, confirm=confirm and doc.status != "failed",
                seen=doc.updated_at.isoformat() if doc.updated_at else None, fingerprint=source_fingerprint(doc))


def missing_numbers(numbers, known, month):
    """Breaks in the company's own numbering: {prefix: [missing numbers]}. `known` spans every month."""
    series = defaultdict(set)
    parse = lambda text: re.fullmatch(r"(.*?)(\d{1,6})[A-Za-z]?", str(text or "").strip())
    for text in numbers:
        if found := parse(text):
            series[found[1]].add((int(found[2]), len(found[2])))
    have = {norm(text) for text in known} | {norm(re.sub(r"[A-Za-z]$", "", str(text or "").strip())) for text in known}
    result = {}
    year, number = month.split("-")
    for prefix, found in series.items():
        values, width = {n for n, _ in found}, max(w for _, w in found)
        if len(values) < 2:
            continue
        # A series that names its month starts again at 1.
        first = 1 if any(code in re.sub(r"\D", "", prefix) for code in (year[2:] + number, year + number)) else min(values)
        span = max(values) - first + 1
        gaps = [f"{prefix}{n:0{width}d}" for n in range(first, max(values) + 1) if n not in values] if span <= 2000 else []
        gaps = [g for g in gaps if norm(g) not in have]
        # Mostly missing means it is not a running number, so do not raise a false alarm.
        if gaps and len(gaps) <= max(3, span // 4):
            result[prefix] = gaps
    return result


async def documents(db, client, month):
    """What arrived for the month, what looks missing, and what only a person can know."""
    from app.services.bill_ledger import bill_rows
    from app.services.month_close import DEAD, month_range, rows_for
    first, last = month_range(month)
    received, statement, cash, bank = Counter(), False, False, False
    numbers, settled, unread = defaultdict(list), {}, []
    for row in await rows_for(db, client, month=month):
        doc, data = row.doc, row.doc.extracted_data or {}
        kind, side = str(data.get("document_type") or doc.document_type or "").lower(), side_of(doc, data)
        number = str(data.get("document_number") or data.get("invoice_number") or "").strip()
        if doc.status == "failed":
            unread.append(dict(id=doc.id, file=doc.file_name))
            received["Could not be read"] += 1
            continue
        if kind == "bank_statement":
            statement = True
            received["Bank statement"] += 1
            continue
        if kind in SUPPORT:
            received["Orders, delivery and return notes"] += 1
            continue
        if doc.status in ("uploaded", "processing"):
            received["Being read"] += 1
            continue
        received[GROUPS.get(side, "Other documents")] += 1
        method = norm(data.get("payment_method"))
        cash = cash or side == "cash_payment_voucher" or "cash" in method and side in SETTLES
        bank = bank or side in ("contra_voucher", "bank_charges_voucher", "bank_interest_received_voucher") or (
            side in ("our_receipt_voucher", "our_payment_voucher") and "cash" not in method)
        if side in OWN and number:
            numbers[GROUPS[side]].append(number)
        if side in SETTLES:
            parts = [p.get("reference") for p in data.get("settlement_allocations") or [] if isinstance(p, dict)]
            parts += [data.get("reference_invoice_number") if "credit" in side else data.get("settles_invoice_number")]
            for ref in {str(p).strip() for p in parts if p and re.search(r"\d", str(p))}:
                settled.setdefault(norm(ref), dict(number=ref, by=[]))["by"].append(
                    dict(id=doc.id, file=doc.file_name, what=SETTLES[side]))

    text = lambda name: Document.extracted_data[name].as_string()
    known = [n for pair in (await db.execute(select(text("document_number"), text("invoice_number")).where(
        Document.tenant_id == client.tenant_id, Document.client_id == client.id, Document.status != "archived"))).all() for n in pair if n]
    references = {norm(n) for n in known}
    references |= {norm(ref) for ref in (await db.scalars(select(Voucher.bill_ref).where(Voucher.tenant_id == client.tenant_id,
        Voucher.client_id == client.id, Voucher.bill_ref.is_not(None), Voucher.status.notin_(DEAD)))).all()}
    if settled.keys() - references:
        references |= {norm(ref) for _, ref in await bill_rows(db, client, last)}
    if not statement:
        statement = bool((await db.execute(select(BankReconciliation.id).where(
            BankReconciliation.tenant_id == client.tenant_id, BankReconciliation.client_id == client.id,
            BankReconciliation.period_start <= last, BankReconciliation.period_end >= first).limit(1))).first())

    items = []

    def ask(key, title, why, *options, action=None, documents=()):
        items.append(dict(key=key, title=title, why=why, action=action, documents=list(documents)[:20],
                          options=[dict(value=value, label=label) for value, label in options], answer=None))

    if unread:
        ask("unread:" + digest(*[d["id"] for d in unread]),
            "1 file could not be read" if len(unread) == 1 else f"{len(unread)} files could not be read",
            "Open each one. If it is blank, damaged or locked, upload a clearer copy.", action="upload", documents=unread)
    for group, own in sorted(numbers.items()):
        for prefix, gaps in sorted(missing_numbers(own, known, month).items()):
            some = ", ".join(gaps[:8]) + (f" and {len(gaps) - 8} more" if len(gaps) > 8 else "")
            ask("gap:" + digest(group, *gaps), f"{group}: {some} {'is' if len(gaps) == 1 else 'are'} missing",
                "Your numbers skip here. Upload what is missing, or tell us the number was never used.",
                ("unused", "Cancelled or never used"), action="upload")
    for ref, found in sorted(settled.items()):
        if ref not in references:
            by = found["by"][0]["what"] if len(found["by"]) == 1 else "more than one document"
            ask("invoice:" + digest(ref), f"Invoice {found['number'][:80]} is not here",
                f"It is named on {by}, but the invoice itself was not uploaded.",
                ("earlier", "It is an older invoice, from before this month"), action="upload", documents=found["by"])
    if not statement:
        ask("statement", "The bank statement is not here yet",
            "You need it for the last step, to prove that every bank payment and receipt is recorded.",
            *([] if bank else [("none", "This company has no bank account")]), action="statement")
    if not received["Journals"]:
        ask("journals", "Were there any month-end journals?",
            "For example depreciation, or a cost you owe but have no bill for yet. Jaxfor cannot see that one was never uploaded.",
            ("none", "No journals this month"), action="upload")
    if not cash:
        ask("cash", "Was anything paid or received in cash?",
            "Small cash expenses are the easiest to forget, and they never show on a bank statement.",
            ("none", "No cash this month"), action="upload")
    ask("bills", "Did every supplier send their bill?",
        "Think of the regular ones: rent, electricity, phone, transport. Jaxfor cannot see a bill that never arrived.",
        ("complete", "Yes, every bill is here"), action="upload")

    notes = {n.key: n for n in await notes_for(db, client, month, "answer")}
    for item in items:
        if (note := notes.get(item["key"])) and note.text in {o["value"] for o in item["options"]}:
            item["answer"] = dict(value=note.text, by=note.actor, at=note.created_at.isoformat())
    return dict(received=[dict(name=name, count=count) for name, count in received.most_common()], items=items,
                open=sum(not i["answer"] for i in items))


def digest(*parts):
    return sha256("\n".join(map(str, parts)).encode()).hexdigest()[:40]


async def notes_for(db, client, month, kind):
    return (await db.scalars(select(MonthNote).where(MonthNote.tenant_id == client.tenant_id,
        MonthNote.client_id == client.id, MonthNote.month == month, MonthNote.kind == kind))).all()


def shown(note):
    return dict(text=note.text, by=note.actor, at=note.created_at.isoformat(), reply=note.reply, replied_by=note.replied_by)


async def find(db, client, month, kind, key):
    return (await db.execute(select(MonthNote).where(MonthNote.tenant_id == client.tenant_id, MonthNote.client_id == client.id,
        MonthNote.month == month, MonthNote.kind == kind, MonthNote.key == key).with_for_update())).scalar_one_or_none()


async def record(db, client, user, action, month, details):
    from app.services.audit_service import log
    await log(db, "client", client.id, action, client_id=client.id, tenant_id=client.tenant_id, actor=user.email,
              details={"month": month, **details})


async def put(db, client, month, kind, key, text, user):
    note = await find(db, client, month, kind, key)
    if not note:
        note = MonthNote(tenant_id=client.tenant_id, client_id=client.id, month=month, kind=kind, key=key)
        db.add(note)
    note.text, note.actor, note.created_at = text, user.email, datetime.utcnow()
    note.reply = note.replied_by = note.replied_at = None
    return note


async def answer(db, client, month, key, value, user):
    """Save or clear one document answer. Only an answer the check offers right now is accepted."""
    item = next((i for i in (await documents(db, client, month))["items"] if i["key"] == key), None)
    if not item or value is not None and value not in {o["value"] for o in item["options"]}:
        raise HTTPException(409, "This check changed. Look at the latest list and answer again.")
    if value is None:
        if note := await find(db, client, month, "answer", key):
            await db.delete(note)
    else:
        await put(db, client, month, "answer", key, value, user)
    await record(db, client, user, "month_check_answered", month, {"check": item["title"], "answer": value})


async def question(db, client, month, document_id, text, user):
    """Park one document for the CA. The document stays held until its own check passes."""
    from app.services.month_close import month_range
    month_range(month)
    found = (await db.execute(select(Document.id).where(Document.id == document_id, Document.client_id == client.id,
        Document.tenant_id == client.tenant_id, Document.status != "archived"))).first()
    if not found:
        raise HTTPException(404, "Document not found")
    await put(db, client, month, "question", document_id, text, user)
    await record(db, client, user, "month_question_asked", month, {"document_id": document_id, "question": text})


async def reply(db, client, month, document_id, text, user):
    note = await find(db, client, month, "question", document_id)
    if not note or note.reply:
        raise HTTPException(409, "This question is no longer open. Refresh to see the latest.")
    note.reply, note.replied_by, note.replied_at = text, user.email, datetime.utcnow()
    await record(db, client, user, "month_question_answered", month, {"document_id": document_id, "reply": text})


async def hand_over(db, client, month, done, user):
    from app.services.month_close import month_range
    month_range(month)
    if done:
        await put(db, client, month, "ready", "month", "ready", user)
    elif note := await find(db, client, month, "ready", "month"):
        await db.delete(note)
    await record(db, client, user, "month_handed_over" if done else "month_taken_back", month, {})
