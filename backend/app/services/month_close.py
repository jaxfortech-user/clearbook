"""Plan a month, take one approval for it, and post it in accounting order.

The approval stores what the administrator saw for every entry: type, date, party,
reference, ledgers, amounts and stock. Entries that still wait for an earlier posting
are included. The runner approves each entry only when its normal checks pass and it
still equals the stored version. Posting itself keeps every existing Tally check.
"""
import calendar
import hashlib
import json
import re
import uuid
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import func, or_, select

from app.core.database import AsyncSessionLocal
from app.models.accounting_work import AccountingJob, AccountingReview
from app.models.client import Client
from app.models.document import Document
from app.models.posting_run import PostingRun
from app.models.user import User
from app.models.voucher import Voucher
from app.services import month_guide
from app.services.accounting_pipeline import POSTED, REVIEWABLE
from app.services.audit_service import log

ACTIVE_JOB = ("queued", "running", "retry")
DEAD = ("rejected", "voided", "cancelled_in_tally")
DRAFT = ("draft", "pending_approval")
STAGES = {"Purchase": 0, "Sales": 1, "Credit Note": 3, "Debit Note": 3}
STAGE_NAMES = ("Purchases and expenses", "Sales", "Receipts, payments and journals", "Credit and debit notes")
RETURNS = {"our_credit_note": ("Credit Note", "buyer_name"), "supplier_credit_note": ("Debit Note", "vendor_name")}
MAX_ITEMS = 500


def stage_of(kind):
    return STAGES.get(kind, 2)


def key(value):
    return " ".join(str(value or "").split()).casefold()


def money(value):
    return str(Decimal(str(value or 0)).quantize(Decimal(".01")))


def month_range(month):
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month or ""):
        raise HTTPException(422, "Choose a valid month.")
    year, number = map(int, month.split("-"))
    return date(year, number, 1), date(year, number, calendar.monthrange(year, number)[1])


def entry_of(v):
    """The accounting an administrator approves, without warehouse or batch detail that posting resolves."""
    rows = v.ledger_entries or []
    stock = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for item in v.stock_items or []:
        total = stock[key(item.get("name")), key(item.get("per") or item.get("unit"))]
        total[0] += Decimal(str(item.get("quantity") or 0))
        total[1] += Decimal(str(item.get("amount") or 0))
    return dict(type=v.voucher_type, date=str(v.voucher_date), party=v.party_name or "", reference=v.bill_ref or "",
                original=v.reference_invoice or "", amount=money(v.amount), vat=money(v.tax_amount),
                currency=v.currency or "AED",
                lines=[dict(ledger=str(r.get("ledger_name") or ""), debit=bool(r.get("is_debit")),
                            amount=money(r.get("amount")), bill=str(r.get("bill_ref") or "")) for r in rows],
                stock=sorted([name, unit, str(q.normalize()), money(a)] for (name, unit), (q, a) in stock.items()))


def digest(entry, doc, projected=False):
    from app.services.source_decisions import equivalent_account
    totals = defaultdict(Decimal)
    for row in entry["lines"]:
        name = equivalent_account(row["ledger"]) if projected else key(row["ledger"])
        totals[str(name), row["debit"], "" if projected else key(row["bill"])] += Decimal(row["amount"])
    # A projected return has no draft yet. Its stock is checked against the original when that posts.
    payload = [entry["type"], entry["date"], key(entry["party"]), key(entry["original"]), entry["amount"], entry["vat"],
               entry["currency"], sorted([*k, money(v)] for k, v in totals.items()),
               None if projected else [key(entry["reference"]), entry["stock"]], doc.content_hash, doc.corrections]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def project_return(doc, client):
    """The entry a credit or debit note will make once its original invoice is posted."""
    from app.api.v1.documents import _apply_declared_side
    from app.services.ai_extraction_service import suggest_voucher_entries
    from app.services.credit_note_reference import normalize_credit_reference
    from app.services.party_resolution import classify_invoice_direction
    own = client.tally_company or client.name
    try:
        data = normalize_credit_reference(classify_invoice_direction(doc.extracted_data or {}, client.trn, own))
        side = data.get("verified_declared_side")
        reference = str(data.get("reference_invoice_number") or "").strip()
        day = date.fromisoformat(str(data.get("document_date") or data.get("invoice_date") or ""))
        if (side not in RETURNS or not reference or data.get("credit_reference_review") or data.get("trn_review")
                or data.get("invoice_direction_review") or data.get("source_evidence_review")):
            return None
        kind, party = RETURNS[side]
        copy = SimpleNamespace(extracted_data=data, declared_side=side, corrections=doc.corrections)
        result = suggest_voucher_entries(_apply_declared_side(copy, client), own_company=own)
        if result.get("needs_review") or result.get("voucher_type") != kind or not result.get("entries"):
            return None
        return entry_of(SimpleNamespace(
            voucher_type=kind, voucher_date=day, party_name=data.get(party), reference_invoice=reference,
            bill_ref=str(data.get("document_number") or data.get("invoice_number") or ""), stock_items=[],
            amount=result.get("total_amount") or data.get("total_amount"), tax_amount=data.get("vat_amount"),
            currency=data.get("currency"), ledger_entries=result["entries"]))
    except (HTTPException, ValueError, TypeError, KeyError, ArithmeticError):
        return None


async def rows_for(db, client, *, month=None, ids=None):
    """Documents with their one active voucher, latest review, and latest posting and preparation work."""
    scope = (Document.tenant_id == client.tenant_id, Document.client_id == client.id, Document.status != "archived")
    active = select(Voucher).where(Voucher.tenant_id == client.tenant_id, Voucher.client_id == client.id,
                                   Voucher.document_id.is_not(None), Voucher.status.notin_(DEAD))
    if ids is not None:
        docs = (await db.scalars(select(Document).where(*scope, Document.id.in_(ids)))).all()
    else:
        first, last = month_range(month)
        dated = func.coalesce(Document.extracted_data["document_date"].as_string(),
                              Document.extracted_data["invoice_date"].as_string())
        any_voucher = active.with_only_columns(Voucher.document_id)
        in_month = any_voucher.where(Voucher.voucher_date.between(first, last))
        docs = (await db.scalars(select(Document).where(*scope, or_(
            Document.id.in_(in_month),
            Document.id.notin_(any_voucher) & or_(dated.is_(None), dated.like(month + "-%"),
                                                  dated.notlike("20__-__-__")))))).all()
    wanted = [d.id for d in docs]
    vouchers = defaultdict(list)
    for v in (await db.scalars(active.where(Voucher.document_id.in_(wanted)))).all():
        vouchers[v.document_id].append(v)
    reviews = {r.document_id: r for r in (await db.scalars(select(AccountingReview).where(
        AccountingReview.tenant_id == client.tenant_id, AccountingReview.client_id == client.id,
        AccountingReview.document_id.in_(wanted)))).all()}
    targets = wanted + [v.id for group in vouchers.values() for v in group]
    posts, preparing = {}, set()
    for job in (await db.scalars(select(AccountingJob).where(
            AccountingJob.tenant_id == client.tenant_id, AccountingJob.target_id.in_(targets),
            or_(AccountingJob.action == "post", AccountingJob.action.in_(("extract", "prepare")) &
                AccountingJob.state.in_(ACTIVE_JOB))).order_by(AccountingJob.created_at, AccountingJob.id))).all():
        if job.action == "post":
            posts[job.target_id] = job
        else:
            preparing.add(job.target_id)
    result = []
    for doc in docs:
        group = vouchers[doc.id]
        v = group[0] if len(group) == 1 else None
        result.append(SimpleNamespace(doc=doc, v=v, duplicate=len(group) > 1, review=reviews.get(doc.id),
                                      job=posts.get(v.id) if v else None, preparing=doc.id in preparing))
    return result


def messages(row):
    from app.services.review_controls import issue_category, structured_issues
    if row.duplicate:
        return [dict(code="duplicate", category="workflow_review", message="More than one entry exists for this document.")]
    if row.doc.status == "failed":
        return [dict(code="source_failed", category="extraction_evidence",
                     message="This file could not be read. Check the original and read it again.")]
    found = structured_issues([i for i in (row.review.issues if row.review else None) or []
                               if isinstance(i, dict)], issue_category)
    return found or [dict(code="check_latest", category="workflow_review", message="Open this document to review its latest check.")]


def setup_need(row):
    """What the company still needs before this document can continue, or None.

    Only when company setup is all that holds it. Any other problem keeps the document on its own row.
    """
    needs, topic = [], None
    for issue in messages(row):
        text, code = issue["message"], issue["code"]
        if code == "company_policy":
            topic = topic or issue.get("subject")
        elif code == "ledger_missing" and issue.get("subject"):
            needs.append(("account", issue["subject"]))
        elif code == "stock_unit_mapping":
            needs.append(("item", ""))
        elif found := re.fullmatch(r"Match or create (.+) in company Tally Setup\.?", text):
            needs.append(("item", found[1]))
        elif found := re.fullmatch(r"Choose a verified Tally godown for (.+?)\.?", text):
            needs.append(("warehouse", found[1]))
        else:
            return None
    if topic:
        return dict(kind="policy", topic=topic, needs=[])
    return dict(kind="masters", topic=None, needs=[dict(type=kind, name=name) for kind, name in dict.fromkeys(needs)]) if needs else None


def waits_for(row, entry):
    """References of earlier entries that are the only thing holding this one back, or None."""
    found = []
    for issue in messages(row):
        text = issue["message"]
        if issue["code"] == "posting_dependency" and issue.get("subject"):
            found += [ref.strip() for ref in issue["subject"].split(",")]
        elif "verified original invoice or opening bill" in text and entry["type"] in ("Receipt", "Payment"):
            found += [r["bill"] for r in entry["lines"] if r["bill"]]
        elif entry["original"] and entry["type"] in ("Credit Note", "Debit Note") and (
                "physical return needs one verified original invoice" in text
                or re.match(r"Original (sales|purchase) invoice .+ was not found for this client", text)):
            found.append(entry["original"])
        else:
            return None
    return sorted({ref for ref in found if ref}) or None


def number_of(doc, entry):
    """A receipt or payment carries the number of the invoice it settles, so show its own number."""
    if entry["type"] in ("Receipt", "Payment"):
        data = doc.extracted_data or {}
        return str(data.get("document_number") or data.get("invoice_number") or "").strip() or (doc.file_name or "").rsplit(".", 1)[0]
    return entry["reference"] or entry["party"]


def asset_question(row, entry, client):
    """Equipment for the company's own use needs an administrator to say asset or expense."""
    from app.services.extended_accounting import check_asset_approval
    if not row.v or row.v.voucher_type != "Purchase":
        return None
    try:
        check_asset_approval(row.doc, client, row.v)
        return None
    except HTTPException as exc:
        message = str(exc.detail)
    catalog = (client.tally_setup or {}).get("catalog") or {}
    groups = catalog.get("ledger_groups") or {}
    under = lambda *wanted: sorted(n for n in catalog.get("ledger_names") or [] if groups.get(key(n)) in wanted)
    assets = under("Fixed Assets")
    return dict(kind="asset", seen=row.doc.updated_at.isoformat(), message=message,
                lines=[str(x.get("description") or "") for x in (row.doc.extracted_data or {}).get("line_items") or [] if isinstance(x, dict)],
                capitalize=assets, expense=under("Direct Expenses", "Indirect Expenses"),
                suggested=next((r["ledger"] for r in entry["lines"] if r["ledger"] in assets), None))


async def return_question(db, row, entry, client):
    """A credit note for goods that names no return note: did the goods move, and from where?"""
    from app.services.ai_extraction_service import suggest_voucher_entries
    from app.services.return_review import choose, confirmed, names_return_note, places
    from app.services.return_stock import item_key
    from app.services.trading_details import normalize_stock_items
    data = row.doc.extracted_data or {}
    if (entry["type"] not in ("Credit Note", "Debit Note") or (row.v and row.v.stock_items) or names_return_note(data)
            or confirmed(row.doc) or data.get("invoice_subtype") != "item_invoice"):
        return None
    stock = normalize_stock_items(suggest_voucher_entries(
        {**data, "document_type": "credit_note"}, own_company=client.tally_company or client.name).get("stock_items") or [], entry["type"])
    if not stock:
        return None
    originals = (await db.scalars(select(Voucher).where(Voucher.tenant_id == client.tenant_id, Voucher.client_id == client.id,
        Voucher.voucher_type == ("Sales" if entry["type"] == "Credit Note" else "Purchase"), Voucher.status.notin_(DEAD),
        func.lower(Voucher.bill_ref) == key(entry["original"]), func.lower(Voucher.party_name) == key(entry["party"])))).all()
    if len(originals) != 1:
        return None
    from app.services.document_links import return_note, return_places
    options, lines = places(originals[0], client), []
    # The uploaded return note already answers this when it proves the same goods, invoice and parties.
    note, problem = await return_note(db, row.doc, entry["original"], stock)
    if note and not problem and return_places(note, client, options, stock):
        return None
    for item in stock:
        k, quantity = item_key(item.get("name")), Decimal(str(item["quantity"]))
        held = [dict(godown=g, batch=b) for (g, b), q in (options.get(k) or {}).items() if q >= quantity]
        lines.append(dict(key=k, name=item["name"], quantity=str(quantity.normalize()), unit=item.get("per") or "", places=held,
                          chosen=bool(choose(options.get(k), quantity, None))))
    return dict(kind="return", seen=row.doc.updated_at.isoformat(), original=entry["original"], supplier=entry["type"] == "Debit Note",
                lines=lines, message=problem or ("The return note does not say which warehouse." if note else
                                                 "Jaxfor found no return note for this credit note."))


async def build_plan(db, client, month):
    first, last = month_range(month)
    run = await open_run(db, client, month)
    held = {i["document_id"]: i for i in (run.items if run else [])}
    plan = dict(clean=[], exceptions=[], stopped=[], waiting=[], posting=0, posted=0, supporting=0, preparing=0, later=[])
    pending, chosen = [], {}

    def ask(row, entry, question):
        title = ("Is this an asset or an expense?" if question["kind"] == "asset" else
                 "Did you send these goods back?" if question["supplier"] else "Did the customer return these goods?")
        plan["exceptions"].append(dict(document_id=row.doc.id, file=row.doc.file_name, title=title, guidance="",
            message=question["message"], category="accounting_decision", party=entry["party"], amount=entry["amount"], decision=question))

    def exception(row, issue, entry=None):
        from app.services.autopilot import describe
        title, guidance = describe(issue)
        plan["exceptions"].append(dict(document_id=row.doc.id, file=row.doc.file_name, title=title, guidance=guidance,
            message=issue["message"], category=issue["category"], party=(entry or {}).get("party"),
            amount=(entry or {}).get("amount"), setup=setup_need(row) if issue["code"] != "dependency" else None,
            ask=month_guide.explain(row.doc, issue)))

    for row in sorted(await rows_for(db, client, month=month), key=lambda r: (r.doc.file_name or "", r.doc.id)):
        doc, v, review = row.doc, row.v, row.review
        state = review.state if review else None
        if v and v.status in POSTED and v.tally_verified_at:
            plan["posted"] += 1
            continue
        if state == "supporting_document":
            plan["supporting"] += 1
            continue
        if v and v.status not in DRAFT:
            entry = entry_of(v)
            view = dict(document_id=doc.id, file=doc.file_name, **entry, number=number_of(doc, entry), stage=stage_of(v.voucher_type),
                        message=str(((row.job.result if row.job else None) or {}).get("message") or ""))
            if row.job and row.job.state in ACTIVE_JOB:
                plan["posting"] += 1
            else:
                plan["stopped"].append(view)
            chosen[doc.id] = (row, entry)
            continue
        if any(i["code"] == "statement_match" for i in (review.issues if review else None) or [] if isinstance(i, dict) and "code" in i):
            plan["later"].append(dict(document_id=doc.id, file=doc.file_name))
            continue
        if doc.status == "failed" and not row.preparing:
            exception(row, messages(row)[0])
            continue
        if doc.status in ("uploaded", "processing", "failed") or state in (None, "preparing") or (
                row.preparing and state not in (*REVIEWABLE, "waiting_for_documents")):
            plan["preparing"] += 1
            continue
        projected = v is None and state == "waiting_for_documents"
        entry = entry_of(v) if v else project_return(doc, client) if state in ("waiting_for_documents", "needs_attention") else None
        question = entry and not row.duplicate and (asset_question(row, entry, client) or await return_question(db, row, entry, client))
        if question:
            ask(row, entry, question)
            continue
        if not entry or row.duplicate or not entry["lines"]:
            exception(row, messages(row)[0], entry)
        elif state == "ready_for_review":
            pending.append((row, entry, projected, []))
        elif state == "awaiting_purchase":
            needs = [i for i in review.issues or [] if isinstance(i, dict)]
            pending.append((row, entry, projected, [("doc", pk) for i in needs for pk in i.get("purchase_documents") or []]))
        elif state == "waiting_for_documents" and (refs := waits_for(row, entry)):
            pending.append((row, entry, projected, [("ref", ref) for ref in refs]))
        else:
            exception(row, messages(row)[0], entry)

    # An entry joins the month only when everything it waits for is posted or approved with it.
    refs = {key(value) for *_, needs in pending for kind, value in needs if kind == "ref"}
    earlier = defaultdict(list)
    if refs:
        for v in (await db.scalars(select(Voucher).where(Voucher.tenant_id == client.tenant_id,
                Voucher.client_id == client.id, Voucher.status.notin_(DEAD),
                func.lower(func.trim(Voucher.bill_ref)).in_(refs)))).all():
            earlier[key(v.bill_ref)].append(v)
    planned = defaultdict(list)
    for row, entry, *_ in pending:
        planned[key(entry["reference"])].append((row.doc.id, entry))

    def candidates(entry, ref):
        """Entries that can satisfy a reference: the same party, or a purchase that supplies a sale."""
        kinds = {"Sales": ("Purchase",), "Credit Note": ("Sales",), "Debit Note": ("Purchase",),
                 "Receipt": ("Sales", "Debit Note"), "Payment": ("Purchase", "Credit Note")}.get(entry["type"], ())
        same = lambda party: entry["type"] == "Sales" or key(party) == key(entry["party"])
        found = {v.document_id or v.id: (v.voucher_type, v.amount, bool(v.status in POSTED and v.tally_verified_at))
                 for v in earlier[key(ref)] if v.voucher_type in kinds and same(v.party_name)}
        for pk, other in planned[key(ref)]:
            if pk not in found and other["type"] in kinds and same(other["party"]):
                found[pk] = (other["type"], other["amount"], False)
        return found

    settled = defaultdict(Decimal)
    for row, entry, _, needs in pending:
        if needs and entry["type"] in ("Receipt", "Payment"):
            for line in entry["lines"]:
                if line["bill"]:
                    settled[entry["type"], key(entry["party"]), key(line["bill"])] += Decimal(line["amount"])
    ready = {row.doc.id for row, _, _, needs in pending if not needs}
    blocked, changed = {}, True
    while changed:
        changed = False
        for row, entry, _, needs in pending:
            if row.doc.id in ready:
                continue
            reason = None
            for kind, value in needs:
                if kind == "doc":
                    if value not in ready and value not in chosen:
                        reason = "It needs a purchase that is not ready."
                    continue
                found = candidates(entry, value)
                if len(found) != 1:
                    reason = f"It waits for {value}, which was not found once in this company."
                    continue
                (pk, (kind_found, amount, posted)), = found.items()
                if not posted and pk not in ready and pk not in chosen:
                    reason = f"It waits for {value}, which is not ready."
                elif not posted and kind_found in ("Sales", "Purchase") and entry["type"] in ("Receipt", "Payment") and (
                        settled[entry["type"], key(entry["party"]), key(value)] > Decimal(str(amount)) + Decimal(".005")):
                    reason = f"The receipts or payments for {value} are more than the invoice."
            if reason is None:
                ready.add(row.doc.id)
                changed = True
            else:
                blocked[row.doc.id] = reason
    for row, entry, projected, needs in pending:
        if row.doc.id not in ready:
            exception(row, dict(code="dependency", category="workflow_review", message=blocked[row.doc.id]), entry)
            continue
        item = dict(document_id=row.doc.id, file=row.doc.file_name, **entry, number=number_of(row.doc, entry), projected=projected,
                    stage=stage_of(entry["type"]), digest=digest(entry, row.doc, projected),
                    after=sorted({value for kind, value in needs if kind == "ref"}))
        before = held.get(row.doc.id)
        # Already covered by the open approval, unchanged and still on its way.
        if before and before["state"] in ("pending", "waiting") and matches(before, entry, row.doc):
            plan["waiting"].append(dict(item, message=before.get("message") or ""))
            continue
        item["changed"] = bool(before)
        plan["clean"].append(item)
    for name in ("clean", "stopped", "waiting"):
        plan[name].sort(key=lambda i: (i["stage"], i["date"], i["reference"], i["document_id"]))
    plan["run"] = run
    plan["version"] = hashlib.sha256(json.dumps(
        [client.id, month, [[i["document_id"], i["digest"]] for i in plan["clean"]],
         [i["document_id"] for i in plan["stopped"]]]).encode()).hexdigest()
    return plan


def matches(item, entry, doc):
    return item["digest"] == digest(entry, doc, bool(item.get("projected")))


async def open_run(db, client, month, *, lock=False):
    query = select(PostingRun).where(PostingRun.tenant_id == client.tenant_id, PostingRun.client_id == client.id,
        PostingRun.month == month, PostingRun.state.in_(("running", "needs_attention")))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return (await db.execute(query)).scalar_one_or_none()


def run_item(source, *, resume=False, actor=None):
    return dict(document_id=source["document_id"], file=source["file"], stage=source["stage"], date=source["date"],
                reference=source.get("number") or source["reference"], digest=source.get("digest"), projected=bool(source.get("projected")),
                actor=actor, started=resume, retry=resume, state="pending", message="", checked=None)


def ask_tally_afresh(client_id):
    """Something may have been added in Tally since the last answer."""
    from types import SimpleNamespace
    from app.core.tally_reuse import forget
    forget(SimpleNamespace(id=client_id, tally_company=None), masters=True)


async def start_worker(db, run, actor_id):
    ask_tally_afresh(run.client_id)
    from app.services.accounting_jobs import enqueue
    active = (await db.execute(select(AccountingJob.id).where(AccountingJob.tenant_id == run.tenant_id,
        AccountingJob.action == "month_run", AccountingJob.target_id == run.id,
        AccountingJob.state.in_(ACTIVE_JOB)).limit(1))).first()
    if not active:
        await enqueue(db, tenant_id=run.tenant_id, client_id=run.client_id, actor_id=actor_id, action="month_run",
                      target_id=run.id, request_key=f"month:{run.id}:{uuid.uuid4()}")


async def save_run(db, client, month, run, items, actor_id):
    if len(items) > MAX_ITEMS:
        raise HTTPException(422, f"A month approval can hold up to {MAX_ITEMS} entries.")
    if run is None:
        run = PostingRun(id=str(uuid.uuid4()), tenant_id=client.tenant_id, client_id=client.id, month=month, actor_id=actor_id)
        db.add(run)
    run.items = sorted(items, key=lambda i: (i["stage"], i["date"], i["reference"], i["document_id"]))
    run.state = "running"
    run.updated_at = datetime.utcnow()
    await db.flush()
    await start_worker(db, run, actor_id)
    return run


async def approve_month(db, client, month, version, user):
    """Save one approval for exactly the entries on screen, then let the worker post them."""
    run = await open_run(db, client, month, lock=True)
    plan = await build_plan(db, client, month)
    if plan["version"] != version:
        raise HTTPException(409, "The month changed while you were reviewing it. Check the updated summary and approve again.")
    if not plan["clean"] and not plan["stopped"]:
        raise HTTPException(409, "There is nothing to approve for this month.")
    fresh = [run_item(i, actor=user.id) for i in plan["clean"]] + [run_item(i, resume=True) for i in plan["stopped"]]
    ids = {i["document_id"] for i in fresh}
    items = [i for i in (run.items if run else []) if i["document_id"] not in ids] + fresh
    run = await save_run(db, client, month, run, items, user.id)
    run.actor_id = user.id
    await log(db, "client", client.id, "month_approved", client_id=client.id, tenant_id=client.tenant_id, actor=user.email,
              details=dict(run=run.id, month=month, version=version,
                           entries=[[i["document_id"], i["digest"]] for i in plan["clean"]],
                           resumed=[i["document_id"] for i in plan["stopped"]]))
    return run


async def resume_month(db, client, month, user):
    """Retry everything that stopped. Entries that changed after approval still need a new approval."""
    run = await open_run(db, client, month, lock=True)
    plan = await build_plan(db, client, month)
    items = [dict(i) for i in (run.items if run else [])]
    for item in items:
        if item["state"] == "failed":
            item.update(retry=True, state="pending", message="")
        elif item["state"] == "waiting":
            item.update(state="pending", checked=None)
    known = {i["document_id"] for i in items}
    items += [run_item(i, resume=True) for i in plan["stopped"] if i["document_id"] not in known]
    if not any(i["state"] == "pending" for i in items):
        raise HTTPException(409, "Nothing is waiting to be resumed.")
    run = await save_run(db, client, month, run, items, user.id)
    await log(db, "client", client.id, "month_resumed", client_id=client.id, tenant_id=client.tenant_id, actor=user.email,
              details=dict(run=run.id, month=month, entries=[i["document_id"] for i in items if i["state"] == "pending"]))
    return run


async def continue_run(db, client, document_id, actor_id):
    """After a decision, an entry the month already covers goes on. It still has to equal what was approved."""
    for run in (await db.execute(select(PostingRun).where(PostingRun.tenant_id == client.tenant_id,
            PostingRun.client_id == client.id, PostingRun.state.in_(("running", "needs_attention")))
            .with_for_update())).scalars().all():
        if any(i["document_id"] == document_id and i["state"] in ("waiting", "failed") and not i["started"] for i in run.items):
            run.items = [dict(i, state="pending", checked=None, message="") if i["document_id"] == document_id else i for i in run.items]
            run.state = "running"
            run.updated_at = datetime.utcnow()
            await start_worker(db, run, actor_id)
            return True
    return False


async def save_return(db, client, document_id, seen, moved, chosen, user):
    """Save whether goods moved. Preparation then checks the answer against the verified original."""
    from app.services.accounting_jobs import enqueue
    from app.services.return_review import source_hash
    doc = (await db.execute(select(Document).where(Document.id == document_id, Document.tenant_id == client.tenant_id,
        Document.client_id == client.id, Document.status != "archived").with_for_update())).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    row = (await rows_for(db, client, ids=[doc.id]))[0]
    if row.v and row.v.status not in DRAFT:
        raise HTTPException(409, "This entry is already approved.")
    entry = entry_of(row.v) if row.v else project_return(doc, client)
    question = entry and await return_question(db, row, entry, client)
    if not question or question["seen"] != seen:
        raise HTTPException(409, "This credit note changed. Refresh and answer again.")
    places = {}
    if moved:
        for line in question["lines"]:
            pick = chosen.get(line["key"]) or (line["places"][0] if line["chosen"] else None)
            if pick not in line["places"]:
                raise HTTPException(422, f"Choose the warehouse and batch for {line['name']}." if line["places"] else
                                    f"The original invoice does not show where {line['name']} is kept. Add its return note.")
            places[line["key"]] = pick
    doc.return_review = dict(moved=moved, places=places, source_hash=source_hash(doc), tenant_id=client.tenant_id,
                             client_id=client.id, reviewed_by=user.email, reviewed_at=datetime.utcnow().isoformat())
    if row.v:
        row.v.status, row.v.rejection_reason = "rejected", "Superseded by reviewed accounting terms"
        doc.status = "reviewed"
    doc.updated_at = datetime.utcnow()
    await log(db, "document", doc.id, "return_confirmed", client_id=client.id, tenant_id=client.tenant_id, actor=user.email,
              details=doc.return_review)
    await enqueue(db, tenant_id=client.tenant_id, client_id=client.id, actor_id=user.id, action="prepare",
                  target_id=doc.id, request_key=f"return:{doc.id}:{uuid.uuid4()}")


async def stop_month(db, client, month, user):
    run = await open_run(db, client, month, lock=True)
    if not run:
        raise HTTPException(409, "No month approval is open.")
    run.state = "stopped"
    run.updated_at = datetime.utcnow()
    await log(db, "client", client.id, "month_stopped", client_id=client.id, tenant_id=client.tenant_id, actor=user.email,
              details=dict(run=run.id, month=month))


async def running(db, client):
    return (await db.execute(select(PostingRun.id).where(PostingRun.tenant_id == client.tenant_id,
        PostingRun.client_id == client.id, PostingRun.state == "running").limit(1))).first() is not None


async def wake(db, client, actor_id):
    """A verified posting can unlock entries that an open approval already covers."""
    for run in (await db.execute(select(PostingRun).where(PostingRun.tenant_id == client.tenant_id,
            PostingRun.client_id == client.id, PostingRun.state == "needs_attention")
            .with_for_update(skip_locked=True))).scalars().all():
        if any(i["state"] == "waiting" for i in run.items):
            run.items = [dict(i, state="pending", checked=None) if i["state"] == "waiting" else i for i in run.items]
            run.state = "running"
            await start_worker(db, run, actor_id)


async def advance(run_id, tenant_id, user):
    """One step. Repeating it after a restart is safe, because progress is read from the entries themselves."""
    wait = {"state": "retry", "wait_reason": "month", "message": "Posting the approved month"}
    async with AsyncSessionLocal() as db:
        run = (await db.execute(select(PostingRun).where(PostingRun.id == run_id, PostingRun.tenant_id == tenant_id)
                                .with_for_update())).scalar_one_or_none()
        if not run or run.state != "running":
            return {"state": "done"}
        client = (await db.execute(select(Client).where(Client.id == run.client_id,
                                                        Client.tenant_id == tenant_id))).scalar_one()
        items = [dict(i) for i in run.items]
        rows = {r.doc.id: r for r in await rows_for(db, client, ids=[i["document_id"] for i in items])}
        startable, busy = [], []
        posted = 0
        for item in items:
            row = rows.get(item["document_id"])
            v, review = (row.v, row.review) if row else (None, None)
            if v and v.status in POSTED and v.tally_verified_at:
                item.update(state="posted", message="", started=True, retry=False)
                posted += 1
            elif not row or row.duplicate:
                item.update(state="failed", retry=False, message="The document or its entry is no longer available.")
            elif v and v.status not in DRAFT:
                item["started"] = True
                if row.job and row.job.state in ACTIVE_JOB:
                    item.update(state="posting", retry=False, message=str((row.job.result or {}).get("message") or ""))
                    busy.append(item["stage"])
                elif item["retry"]:
                    startable.append((item, row, True))
                else:
                    item.update(state="failed", message=str(((row.job.result if row.job else None) or {}).get("message")
                                                            or "Posting stopped before Tally confirmed it."))
            elif item["started"]:
                item.update(state="changed", retry=False, message="The approval was withdrawn. Review this entry again.")
            elif item["state"] in ("failed", "changed"):
                continue
            elif row.preparing:
                item.update(state="pending", message="Checking")
                busy.append(item["stage"])
            elif v and review and review.voucher_id == v.id and review.state == "ready_for_review":
                if not matches(item, entry_of(v), row.doc):
                    item.update(state="changed", message="This entry changed after you approved the month. Review it again.")
                else:
                    startable.append((item, row, False))
            else:
                entry = entry_of(v) if v else project_return(row.doc, client)
                after = waits_for(row, entry) if entry else None
                item.update(state="waiting", message=f"Posts after {', '.join(after)}." if after else messages(row)[0]["message"])
        stage = min((item["stage"] for item, *_ in startable), default=None)
        if stage is not None and not any(s < stage for s in busy):
            for item, row, resume in [s for s in startable if s[0]["stage"] == stage]:
                await _start(run, client, item, row, resume, user)
            outcome = wait
        elif startable or busy:
            outcome = wait
        else:
            # Recheck each waiting entry once after the last posting, then stop and say why.
            mark = f"{posted}:{sum(i['state'] == 'failed' for i in items)}"
            stale = [i for i in items if i["state"] == "waiting" and i["checked"] != mark]
            if stale:
                from app.services.accounting_jobs import enqueue
                ask_tally_afresh(client.id)
                for item in stale:
                    item["checked"] = mark
                    await enqueue(db, tenant_id=tenant_id, client_id=client.id, actor_id=user.id, action="prepare",
                                  target_id=item["document_id"], request_key=f"prepare:{item['document_id']}:{uuid.uuid4()}")
                outcome = wait
            else:
                run.state = "completed" if posted == len(items) else "needs_attention"
                await log(db, "client", client.id, "month_" + run.state, client_id=client.id, tenant_id=tenant_id,
                          actor=user.email, details=dict(run=run.id, month=run.month, posted=posted, total=len(items)))
                from app.services.accounting_jobs import enqueue_company_preparation
                await enqueue_company_preparation(db, client.id, tenant_id, user.id, f"{run.id}:{posted}:{uuid.uuid4()}")
                outcome = {"state": "done", "posted": posted, "total": len(items)}
        run.items = items
        run.updated_at = datetime.utcnow()
        await db.commit()
        return outcome


async def _start(run, client, item, row, resume, user):
    """Use the ordinary approval and recovery paths, each in its own transaction."""
    from app.api.v1.accounting_review import ReviewedItem, approve_reviewed_item, queue_recovery
    from app.services.accounting_pipeline import proposal_fingerprint
    async with AsyncSessionLocal() as db:
        try:
            if resume:
                await queue_recovery(db, user, client, row.v.id, resend=True)
            else:
                approver = await db.get(User, item["actor"])
                if not approver or not approver.is_active or (approver.role != "super_admin"
                        and (approver.role != "ca_admin" or approver.tenant_id != run.tenant_id)):
                    raise HTTPException(403, "The person who approved this month can no longer approve postings.")
                current = proposal_fingerprint(row.doc, row.v, client)
                review = (await db.execute(select(AccountingReview).where(
                    AccountingReview.document_id == row.doc.id).with_for_update())).scalar_one()
                if review.fingerprint != current:
                    raise HTTPException(503, "Checking")
                await log(db, "voucher", row.v.id, "approved_with_month", client_id=client.id, tenant_id=run.tenant_id,
                          actor=approver.email, details=dict(run=run.id, digest=item["digest"]))
                await approve_reviewed_item(db, approver, client.id,
                                            ReviewedItem(document_id=row.doc.id, fingerprint=current))
            await db.commit()
            item.update(state="posting", started=True, retry=False, message="")
        except HTTPException as exc:
            await db.rollback()
            if exc.status_code == 503:
                item.update(state="waiting", message="Checking", checked=None)
            else:
                item.update(state="failed", retry=False, message=str(exc.detail))


def summary(entries):
    groups, ledgers = {}, defaultdict(lambda: [Decimal(0), Decimal(0)])
    for entry in entries:
        group = groups.setdefault(entry["type"], dict(type=entry["type"], stage=entry["stage"], count=0,
                                                      amount=Decimal(0), vat=Decimal(0)))
        group["count"] += 1
        group["amount"] += Decimal(entry["amount"])
        group["vat"] += Decimal(entry["vat"])
        for row in entry["lines"]:
            ledgers[row["ledger"]][0 if row["debit"] else 1] += Decimal(row["amount"])
    debit, credit = (sum((v[side] for v in ledgers.values()), Decimal(0)) for side in (0, 1))
    return dict(groups=[dict(g, amount=money(g["amount"]), vat=money(g["vat"]))
                        for g in sorted(groups.values(), key=lambda g: (g["stage"], g["type"]))],
                ledgers=[dict(ledger=name, debit=money(d), credit=money(c)) for name, (d, c) in sorted(ledgers.items())],
                debit=money(debit), credit=money(credit), balanced=debit == credit)


async def months(db, client):
    dated = func.coalesce(Document.extracted_data["document_date"].as_string(),
                          Document.extracted_data["invoice_date"].as_string())
    found = {str(d)[:7] for d in (await db.scalars(select(dated).where(Document.tenant_id == client.tenant_id,
        Document.client_id == client.id, Document.status != "archived", dated.like("20__-__-__")).distinct())).all()}
    found |= {str(d)[:7] for d in (await db.scalars(select(Voucher.voucher_date).where(
        Voucher.tenant_id == client.tenant_id, Voucher.client_id == client.id, Voucher.document_id.is_not(None),
        Voucher.status.notin_(DEAD)).distinct())).all()}
    return sorted((m for m in found if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", m)), reverse=True)


async def view(db, client, month=None):
    available = await months(db, client)
    if not month:
        # Open on the earliest month that still has entries to finish.
        unfinished = {str(d)[:7] for d in (await db.scalars(select(Voucher.voucher_date).where(
            Voucher.tenant_id == client.tenant_id, Voucher.client_id == client.id, Voucher.document_id.is_not(None),
            Voucher.status.notin_(DEAD), Voucher.tally_verified_at.is_(None)).distinct())).all()}
        month = min(unfinished & set(available), default=None) or (available[0] if available else None)
    if not month:
        return dict(months=[], month=None)
    plan = await build_plan(db, client, month)
    asked = {n.key: month_guide.shown(n) for n in await month_guide.notes_for(db, client, month, "question")}
    for row in plan["exceptions"]:
        row["asked"] = asked.get(row["document_id"])
    ready = next(iter(await month_guide.notes_for(db, client, month, "ready")), None)
    run = plan.pop("run")
    latest = run or (await db.execute(select(PostingRun).where(PostingRun.tenant_id == client.tenant_id,
        PostingRun.client_id == client.id, PostingRun.month == month).order_by(PostingRun.created_at.desc()).limit(1))).scalar_one_or_none()
    progress = None
    if latest:
        state = latest.state
        if state == "running":
            job = (await db.execute(select(AccountingJob).where(AccountingJob.tenant_id == client.tenant_id,
                AccountingJob.action == "month_run", AccountingJob.target_id == latest.id)
                .order_by(AccountingJob.created_at.desc(), AccountingJob.id.desc()).limit(1))).scalar_one_or_none()
            if not job or job.state not in ACTIVE_JOB:
                state = "needs_attention"
        stages = [dict(name=name, total=sum(i["stage"] == n for i in latest.items),
                       posted=sum(i["stage"] == n and i["state"] == "posted" for i in latest.items))
                  for n, name in enumerate(STAGE_NAMES)]
        progress = dict(state=state, total=len(latest.items), posted=sum(i["state"] == "posted" for i in latest.items),
                        stages=[s for s in stages if s["total"]],
                        items=[{k: i[k] for k in ("document_id", "file", "reference", "state", "message")}
                               for i in latest.items if i["state"] != "posted"])
    resumable = len(plan["stopped"]) + sum(
        i["state"] in ("failed", "waiting") and i["document_id"] not in {s["document_id"] for s in plan["stopped"]}
        for i in (run.items if run else []))
    return dict(months=available, month=month, **plan, ready=month_guide.shown(ready) if ready else None, summary=summary(plan["clean"] + plan["stopped"]),
                run=progress, resumable=0 if progress and progress["state"] == "running" else resumable)
