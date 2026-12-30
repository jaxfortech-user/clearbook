"""Link documents by facts: a number this company already knows, printed on the page, and proof that it fits.

Wording is only a hint. Every company phrases its papers differently, so a link here needs the exact number,
the same two parties, and an amount or items that agree. One match links. None, or more than one, asks a person.
"""
from decimal import Decimal, InvalidOperation
import re

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.document import Document
from app.models.voucher import Voucher

DEAD = ("rejected", "voided", "cancelled_in_tally")
# What a receipt or payment can settle: its invoices first, then a credit being refunded.
SETTLES = {"Receipt": (("Sales", "our_sales_invoice", "buyer"), ("Debit Note", "supplier_credit_note", "vendor")),
           "Payment": (("Purchase", "supplier_invoice", "vendor"), ("Credit Note", "our_credit_note", "buyer"))}
FINANCIAL = {"purchase_invoice", "sales_invoice", "tax_invoice", "invoice", "credit_note", "debit_note", "receipt",
             "payment_voucher", "bank_statement", "journal_voucher", "contra_voucher", "bank_charges_voucher"}
TOKEN = re.compile(r"(?<![\w/.-])[A-Z][A-Z0-9]*(?:[-/][A-Z0-9]+)*[-/]\d{2,}(?![\w/-])", re.I)


def key(value):
    return " ".join(str(value or "").split()).casefold()


def distinctive(number):
    """Long enough, and not something that could also be a price, a quantity or a year."""
    number = str(number or "").strip()
    return len(number) >= (6 if number.isdigit() else 4) and any(c.isdigit() for c in number)


def printed(text, number):
    """The whole number, never a part of a longer one or of an amount."""
    number = str(number or "").strip()
    return bool(number) and bool(re.search(r"(?<![\w/.,-])" + re.escape(number) + r"(?![\w/-]|[.,]\d)", str(text or ""), re.I))


def number_of(data):
    return str((data or {}).get("document_number") or (data or {}).get("invoice_number") or "").strip()


def money(value):
    try:
        value = Decimal(str(value))
        return value if value.is_finite() else None
    except InvalidOperation:
        return None


async def printed_bills(db, doc, v, client):
    """This party's own bills that are printed on a receipt or payment: {number: total}."""
    from app.services.bill_ledger import bill_rows
    data, party = doc.extracted_data or {}, key(v.party_name)
    text = str(data.get("source_text") or "")
    own = {key(data.get(k)) for k in ("document_number", "invoice_number", "payment_reference")}
    if not text or not party or v.voucher_type not in SETTLES:
        return {}
    for kind, side, role in SETTLES[v.voucher_type]:
        found = {}
        for ref, amount in (await db.execute(select(Voucher.bill_ref, Voucher.amount).where(
                Voucher.tenant_id == client.tenant_id, Voucher.client_id == client.id, Voucher.voucher_type == kind,
                Voucher.bill_ref.is_not(None), func.lower(func.trim(Voucher.party_name)) == party,
                Voucher.status.notin_(DEAD)))).all():
            found.setdefault(key(ref), (ref.strip(), money(amount)))
        # An invoice that is uploaded but not prepared yet is known too.
        for other in (await db.execute(select(Document).where(Document.tenant_id == client.tenant_id,
                Document.client_id == client.id, Document.id != doc.id, Document.status.notin_(("archived", "failed")),
                Document.extracted_data[role + "_name"].as_string().is_not(None)))).scalars().all():
            values = other.extracted_data or {}
            if (other.declared_side or values.get("verified_declared_side")) == side and key(values.get(role + "_name")) == party:
                found.setdefault(key(number_of(values)), (number_of(values), money(values.get("total_amount"))))
        if kind in ("Sales", "Purchase"):
            for row in await bill_rows(db, client, v.voucher_date):
                if key(row["party"]) == party and row["side"] == ("ar" if kind == "Sales" else "ap"):
                    found.setdefault(key(row["reference"]), (row["reference"].strip(), None))
        found = {ref: amount for k, (ref, amount) in found.items() if k not in own and distinctive(ref) and printed(text, ref)}
        if found:
            return found
    return {}


async def known_settlement(db, doc, v, client):
    """The one bill this receipt or payment settles, or None when a person must decide."""
    found = await printed_bills(db, doc, v, client)
    if len(found) != 1:
        return None
    (ref, total), = found.items()
    amount = money(v.amount)
    # More than the bill is an overpayment or a payment for something else as well.
    return ref if total is None or amount is not None and amount <= total + Decimal(".005") else None


def unexplained(data):
    """Numbers shaped like a bill that this company has no record of, on a page that speaks of bills."""
    text = str((data or {}).get("source_text") or "")
    if not re.search(r"\b(?:invoice|bill|settle)", text, re.I):
        return []
    known = " ".join(str(data.get(k) or "") for k in ("document_number", "invoice_number", "payment_reference", "bank_account",
                                                      "cash_account", "cheque_number", "purchase_order_number")).casefold()
    lines = [line for line in text.splitlines() if not re.search(r"\b(?:cheque|check|chq|account|a/c|iban|order|licen[cs]e|transaction|bank)\b", line, re.I)]
    found = {}
    for line in lines:
        for match in TOKEN.finditer(line):
            if match[0].casefold() not in known and not re.fullmatch(r"(?:chq|po|trn|tel|fax)[-/].*", match[0], re.I):
                found.setdefault(match[0].casefold(), match[0])
    return list(found.values())


def same_item(line, name):
    """The same words, with the item code allowed to be missing from one paper but never different."""
    from app.services.return_stock import item_key
    code = re.compile(r"(?<![\w-])[a-z]+[a-z/-]*\d[\w/-]*(?![\w-])", re.I)
    def parts(text):
        text = " ".join(str(text or "").split())
        return item_key(" ".join(re.sub(r"[()\[\]|,:]", " ", code.sub(" ", text)).split()).strip(" -")), {c.casefold() for c in code.findall(text)}
    description = line.get("description") or line.get("name")
    if item_key(description) == item_key(name):
        return True
    (words, codes), (other, others) = parts(description), parts(name)
    codes |= parts(line.get("sku") or line.get("item_code") or "")[1]
    return bool(words) and words == other and (not codes or not others or codes == others)


async def return_note(db, doc, reference, stock):
    """The physical return note behind a credit note: (document, None), (document, problem) or (None, None)."""
    from app.services.party_resolution import TRN_RE, canonical_digits
    from app.services.return_stock import unit_key
    data = doc.extracted_data or {}
    text, number = str(data.get("source_text") or ""), number_of(data)
    parties = set(TRN_RE.findall(canonical_digits(text)))
    if not text or not distinctive(reference) or len(parties) != 2:
        return None, None
    matches = []
    for other in (await db.execute(select(Document).where(Document.tenant_id == doc.tenant_id, Document.client_id == doc.client_id,
            Document.id != doc.id, Document.status.notin_(("uploaded", "processing", "failed", "archived"))))).scalars().all():
        note = other.extracted_data or {}
        page = str(note.get("source_text") or "")
        if str(note.get("document_type") or "").lower() in FINANCIAL or not re.search(r"\breturn", page, re.I):
            continue
        # Either paper may name the other. Both must name the same invoice and the same two companies.
        named = distinctive(number_of(note)) and printed(text, number_of(note)) or distinctive(number) and printed(page, number)
        if named and printed(page, reference) and set(TRN_RE.findall(canonical_digits(page))) == parties:
            matches.append(other)
    if len(matches) != 1:
        return None, None
    note, = matches
    values, name = note.extracted_data or {}, number_of(note.extracted_data) or note.file_name
    day = lambda d: d.get("document_date") or d.get("invoice_date")
    if not day(values) or day(values) != day(data):
        return note, "Different return and credit dates need separate reviewed stock movements"
    lines = [line for line in values.get("line_items") or [] if isinstance(line, dict)]
    pairs = [[line for line in lines if same_item(line, row.get("name"))] for row in stock]
    if len(lines) != len(stock) or any(len(found) != 1 for found in pairs) or len({id(found[0]) for found in pairs}) != len(stock):
        return note, f"Return note {name} lists different items from the credit note."
    for row, (line,) in zip(stock, pairs):
        unit = line.get("unit") or line.get("per")
        if money(line.get("quantity")) != money(row.get("quantity")) or unit and unit_key(unit) != unit_key(row.get("per") or row.get("unit")):
            return note, f"Return note {name} shows a different quantity of {row.get('name')} from the credit note."
    return note, None


def return_places(note, client, options, stock):
    """The warehouse for each returned item, or None when the note and the original invoice do not settle it."""
    from app.services.return_review import choose
    from app.services.return_stock import item_key
    page = " ".join(str((note.extracted_data or {}).get("source_text") or "").split())
    catalog = (getattr(client, "tally_setup", None) or {}).get("catalog") or {}
    named = [g for g in catalog.get("godowns") or [] if printed(page, g)]
    result = {}
    for row in stock:
        k, quantity = item_key(row.get("name")), Decimal(str(row["quantity"]))
        held = {place: q for place, q in (options.get(k) or {}).items() if not named or place[0] in named}
        place = choose(held, quantity, None)
        if not place:
            return None
        result[k] = dict(godown=place[0], batch=place[1])
    return result


async def proven_return(db, doc, client, original, stock):
    """A confirmed-return answer taken from the uploaded return note itself. Raises when the note disagrees."""
    from app.services.accounting_pipeline import verify_source_quality
    from app.services.return_review import places
    note, problem = await return_note(db, doc, (doc.extracted_data or {}).get("reference_invoice_number"), stock)
    if not note:
        return None
    if problem:
        raise HTTPException(422, problem)
    if (note.extracted_data or {}).get("intelligence"):
        await verify_source_quality(db, note)
    where = return_places(note, client, places(original, client), stock)
    return dict(moved=True, places=where) if where else None
