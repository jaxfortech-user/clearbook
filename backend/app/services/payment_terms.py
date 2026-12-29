"""Read printed credit terms. An unclear or qualified wording returns nothing."""
import re

DAYS = r"(?:net\s+)?([0-9]{1,4})\s*(?:calendar\s+)?days?\b"
# Days counted from anything except the invoice are not a plain credit period.
PLAIN = (r"(?!\s+(?:after|from|of)\s+(?!(?:the\s+)?(?:date\s+of\s+)?(?:the\s+)?invoice)"
         r"|\s*(?:eom\b|end\s+of\s+month))")
SEP = r"\s*[:\-\u2013]?\s*"
PATTERNS = tuple(re.compile(p, re.I | re.M) for p in (
    r"\b(?:payment|credit)\s+(?:terms?|period|days)" + SEP + DAYS + PLAIN,
    r"^\s*terms?" + SEP + DAYS + PLAIN,
    r"(?:^\s*|\b(?:payment|credit)\s+)terms?" + SEP + r"net\s+([0-9]{1,3})\s*$",
    r"^\s*net\s+([0-9]{1,4})\s*days?\b" + PLAIN,
    r"(?:^\s*|\b(?:payment|invoice|balance|amount)\s+(?:is\s+)?)(?:due|payable)\s+(?:with)?in\s+" + DAYS + PLAIN,
))


def invoice_terms(data):
    text = str((data or {}).get("source_text") or "")
    return {int(days) for pattern in PATTERNS for days in pattern.findall(text)}


def credit_days(data):
    """One clear period, or zero when the invoice is silent or contradicts itself."""
    days = {d for d in invoice_terms(data) if d <= 3650}
    return next(iter(days)) if len(days) == 1 else 0
