"""Do not ask Tally the same question twice while posting.

Only a posting job reuses answers, only within one approved month (or one single entry), and only answers to exactly
the same request for the same company. A failed entry clears them, so a master added in Tally is seen on the next try.
Lists that postings do not change (ledgers, items, units, warehouses) are kept for a few minutes and dropped as soon as
Jaxfor changes a master. Everything about vouchers and stock is dropped before any entry is sent, so the read-back after
a write is always live. The company check made just before each write never comes through here."""
from contextlib import contextmanager
from contextvars import ContextVar
import re
from time import monotonic

MASTERS = {"CBGODOWNS", "CBSTOCKITEMS", "CBSTOCKGROUPS", "CBUNITS", "CBITEMOPENINGBATCHES", "CBOPENINGSTOCK", "CBPOLICYCURRENCIES",
           "CBINVOICELEDGERPREPARATION", "CBPOSTINGLEDGERNAMES", "CBLEDGERREADINESS"}
MOMENT = {"CBEXACTPAPERREFERENCE", "CBLINKEDVOUCHERS", "CBVOUCHERREADBACK", "CBCLOSINGSTOCK"}
MASTER_SECONDS, MOMENT_SECONDS = 300, 20

_posting = ContextVar("tally_reuse", default=None)
_answers = {}


@contextmanager
def posting(approval):
    token = _posting.set(approval)
    try:
        yield
    finally:
        _posting.reset(token)


def _kind(xml):
    """How long an answer may live: masters, moment, or not at all."""
    found = re.findall(r"<ID(?:\s[^>]*)?>\s*([^<]*?)\s*</ID>", xml)
    if len(found) != 1:
        return None
    if re.search(r"<SUBTYPE>\s*Company\s*</SUBTYPE>", xml):
        return "masters"
    name = found[0].upper()
    return "masters" if name in MASTERS else "moment" if name in MOMENT else None


def _question(xml, kind):
    """Masters do not depend on the period, so the entry's date in the request does not make it a new question."""
    return re.sub(r"<SV(?:FROM|TO)DATE>[^<]*</SV(?:FROM|TO)DATE>", "", xml) if kind == "masters" else xml


def _good(answer):
    return (re.search(r"<COLLECTION\b", answer) or re.search(r"<GUID\b[^>]*>\s*[^<\s]", answer)) and not re.search(
        r"<(?:LINEERROR|IMPORTERROR|ERRORMSG|ERROR)\b", answer)


def _scope(client):
    return (_posting.get(), getattr(client, "tenant_id", None), getattr(client, "id", None), getattr(client, "tally_company", None),
            getattr(client, "connector_id", None), (getattr(client, "tally_setup", None) or {}).get("company_guid"))


def recall(client, xml):
    if not _posting.get():
        return None
    saved = _answers.get(_scope(client), {}).get(_question(xml, _kind(xml)))
    return saved[1] if saved and saved[0] > monotonic() else None


def remember(client, xml, answer):
    if not _posting.get() or not isinstance(answer, str):
        return
    kind = _kind(xml)
    if not kind or not _good(answer):
        return
    now = monotonic()
    for scope in [s for s, rows in _answers.items() if all(until <= now for until, *_ in rows.values())]:
        del _answers[scope]
    _answers.setdefault(_scope(client), {})[_question(xml, kind)] = (now + (MASTER_SECONDS if kind == "masters" else MOMENT_SECONDS), answer, kind)


def forget(client, *, masters):
    """Called before anything is sent, by any task, so a failed or uncertain write also starts from live answers."""
    for scope in list(_answers):
        if scope[2] == getattr(client, "id", None) or (scope[3] and scope[3] == getattr(client, "tally_company", None)):
            if masters:
                del _answers[scope]
            else:
                _answers[scope] = {k: v for k, v in _answers[scope].items() if v[2] == "masters"}
