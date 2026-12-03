"""Canonical bank transaction signatures for repeated-upload detection."""
from decimal import Decimal


def transaction_key(row):
    return (str(row["transaction_date"]), " ".join((row["description"] or "").split()).casefold(),
            (row["reference"] or "").strip().casefold(),
            str(Decimal(str(row["debit"] or 0)).normalize()), str(Decimal(str(row["credit"] or 0)).normalize()),
            str(Decimal(str(row["balance"])).normalize()) if row["balance"] is not None else None)
