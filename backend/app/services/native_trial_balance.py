"""Read the condensed Trial Balance directly, without calculated master exports."""
from decimal import Decimal
import re
from xml.sax.saxutils import escape

from app.core.tally_routing import route_tally_xml
from app.services.financial_reports import verified_point
from app.services.linked_tally import xml_root


def _closing(info, side):
    tag = f"DSPCL{side}AMT"
    cells = info.findall(f"{tag}/{tag}A")
    if len(cells) != 1 or len(info.findall(tag)) != 1 or len(cells[0]):
        raise ValueError("Missing or ambiguous Trial Balance column.")
    raw = (cells[0].text or "").strip()
    if not raw:
        return None
    raw = raw.replace("(-)", "-").replace("- ", "-")
    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", raw):
        raise ValueError("Invalid Trial Balance amount.")
    value = Decimal(raw.replace(",", ""))
    if side == "CR" and value < 0:
        raise ValueError("Unexpected negative credit in Trial Balance.")
    return abs(value)


def parse_trial_balance(raw):
    root = xml_root(raw)
    if root.tag != "ENVELOPE" or root.findtext(".//STATUS") == "0":
        raise ValueError("Tally did not return a valid Trial Balance.")
    entries, seen = [], set()
    debit = credit = Decimal(0)
    name = None
    for node in root.iter():
        if node.tag == "DSPACCNAME":
            labels = node.findall("DSPDISPNAME")
            if name is not None or len(labels) != 1:
                raise ValueError("Incomplete Trial Balance row.")
            name = " ".join((labels[0].text or "").split())
            key = name.casefold().rstrip(":").strip()
            if not key or key in seen or key in {"total", "grand total", "difference in opening balances"}:
                raise ValueError("Check duplicate groups, totals or opening differences in Tally Trial Balance.")
            seen.add(key)
        elif node.tag == "DSPACCINFO":
            if name is None:
                raise ValueError("Unmatched amount in Trial Balance.")
            dr, cr = _closing(node, "DR"), _closing(node, "CR")
            if dr is not None or cr is not None:
                dr, cr = dr or Decimal(0), cr or Decimal(0)
                debit += dr
                credit += cr
                entries.append({"ledger": name, "opening_dr": None, "opening_cr": None,
                                "transactions_dr": None, "transactions_cr": None,
                                "closing_dr": float(dr), "closing_cr": float(cr)})
            name = None
    if name is not None or not entries:
        raise ValueError("Incomplete or empty Trial Balance.")
    if debit != credit:
        raise ValueError("The live trial balance does not reconcile.")
    return {"groups": [{"name": "Account groups (condensed)", "entries": entries}],
            "totals": {"debit": float(debit), "credit": float(credit)}}


async def read_trial_balance(client, start, end):
    gateway, company = await verified_point(client, end)
    start = max(start, gateway.first)
    xml = (
        '<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>'
        '<TYPE>Data</TYPE><ID>Trial Balance</ID></HEADER><BODY><DESC><STATICVARIABLES>'
        f'<SVCURRENTCOMPANY>{escape(gateway.company)}</SVCURRENTCOMPANY>'
        f'<SVFROMDATE TYPE="Date">{start:%d-%b-%Y}</SVFROMDATE>'
        f'<SVTODATE TYPE="Date">{end:%d-%b-%Y}</SVTODATE>'
        '<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT><EXPLODEFLAG>No</EXPLODEFLAG>'
        '</STATICVARIABLES></DESC></BODY></ENVELOPE>'
    )
    return parse_trial_balance(await route_tally_xml(client, xml)), client.tally_setup["company_guid"]
