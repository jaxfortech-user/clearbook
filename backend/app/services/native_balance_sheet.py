"""Read Tally's condensed Balance Sheet without computing item or ledger balances."""
import logging
import re
from decimal import Decimal
from xml.sax.saxutils import escape

from app.core.tally_routing import route_tally_xml
from app.services.linked_tally import TallyGateway, txt, xml_root

logger = logging.getLogger(__name__)

_SECTIONS = {
    "assets": {"fixed assets", "investments", "current assets", "misc. expenses (asset)",
               "miscellaneous expenses (asset)"},
    "liabilities": {"loans (liability)", "current liabilities", "branch / divisions"},
    "equity": {"capital account", "profit & loss a/c", "profit and loss a/c", "reserves & surplus"},
}
_GROUPS = {label: section for section, labels in _SECTIONS.items() for label in labels}


def _entries(root):
    """Tally pairs each display name with one amount and may add blank columns."""
    name = None
    blank = False
    populated = False
    for node in root.iter():
        if node.tag == "DSPDISPNAME":
            if name:
                if not blank:
                    raise ValueError("Missing amount in Tally Balance Sheet.")
                yield name, Decimal(0)
            name = " ".join((node.text or "").split()).rstrip(":").strip()
            blank = False
        elif node.tag == "BSAMT":
            if txt(node, "BSSUBAMT"):
                raise ValueError("Expected a condensed Balance Sheet from Tally.")
            raw = txt(node, "BSMAINAMT")
            if not raw:
                # A blank cell may precede a populated column. Only settle it
                # at the row boundary, and only for an explicit empty pair.
                main, sub = node.find("BSMAINAMT"), node.find("BSSUBAMT")
                if main is None or sub is None or len(main) or len(sub):
                    raise ValueError("Missing amount in Tally Balance Sheet.")
                blank = True
                continue
            if not name:
                raise ValueError("Ambiguous or multi-column Tally Balance Sheet.")
            raw = raw.replace("(-)", "-").replace("- ", "-")
            if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", raw):
                raise ValueError("Invalid amount in Tally Balance Sheet.")
            populated = True
            yield name, Decimal(raw.replace(",", ""))
            name = None
    if name:
        if not blank:
            raise ValueError("Incomplete Tally Balance Sheet.")
        yield name, Decimal(0)
    if not populated:
        raise ValueError("No populated amounts in Tally Balance Sheet.")


def parse_balance_sheet(raw):
    root = xml_root(raw)
    if root.tag != "ENVELOPE" or root.findtext(".//STATUS") == "0":
        raise ValueError("Tally did not return a valid Balance Sheet.")
    result = {key: [] for key in _SECTIONS}
    totals = dict.fromkeys(_SECTIONS, Decimal(0))
    seen = set()
    for name, amount in _entries(root):
        key = name.casefold()
        if key in seen:
            raise ValueError("Duplicate group in Tally Balance Sheet.")
        seen.add(key)
        if key in ("suspense a/c", "difference in opening balances"):
            if amount:
                raise ValueError("Resolve suspense or opening differences in Tally before using the Balance Sheet.")
            continue
        section = _GROUPS.get(key)
        if not section:
            raise ValueError(f"Unsupported Balance Sheet group '{name[:80]}'. Check the condensed report in Tally.")
        # Tally exports negative debits. Preserve contra balances and losses.
        balance = -amount if section == "assets" else amount
        totals[section] += balance
        result[section].append({"name": name, "amount": float(balance)})
    if not any(result.values()):
        raise ValueError("No Balance Sheet groups returned by Tally.")
    combined = totals["liabilities"] + totals["equity"]
    if totals["assets"] != combined:
        raise ValueError("Tally Balance Sheet totals do not reconcile. Check the report in Tally.")
    return {**result, **{f"total_{key}": float(value) for key, value in totals.items()},
            "total_liabilities_and_equity": float(combined), "balanced": True}


async def read_balance_sheet(client, as_of):
    gateway = TallyGateway(client, client.tally_company, as_of, as_of)
    stage = "company_identity"
    try:
        company = await gateway.object("Company", gateway.company, ["Name", "GUID", "BooksFrom"])
        guid = txt(company, "GUID")
        if not guid or guid != (client.tally_setup or {}).get("company_guid"):
            raise ValueError("Verify the Tally company identity before reading the Balance Sheet.")
        start = txt(company, "BOOKSFROM")
        if start and start > as_of.strftime("%Y%m%d"):
            raise ValueError("Select a date on or after the start of this company's books.")
        stage = "balance_sheet_export"
        # A balance sheet is cumulative. Do not override its opening period.
        xml = (
            '<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>'
            '<TYPE>Data</TYPE><ID>Balance Sheet</ID></HEADER><BODY><DESC><STATICVARIABLES>'
            f'<SVCURRENTCOMPANY>{escape(gateway.company)}</SVCURRENTCOMPANY>'
            f'<SVTODATE TYPE="Date">{as_of:%d-%b-%Y}</SVTODATE>'
            '<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT><EXPLODEFLAG>No</EXPLODEFLAG>'
            '</STATICVARIABLES></DESC></BODY></ENVELOPE>'
        )
        raw = await route_tally_xml(client, xml)
        stage = "balance_sheet_validation"
        return parse_balance_sheet(raw), guid
    except Exception as exc:
        logger.warning("Balance sheet failed client=%s stage=%s error=%s", client.id, stage, type(exc).__name__)
        if isinstance(exc, TimeoutError) or "did not respond" in str(exc).lower():
            raise ConnectionError("Tally did not respond to the Balance Sheet request. No entries were sent. "
                                  "Wait for Tally to respond before requesting another report.") from exc
        raise
