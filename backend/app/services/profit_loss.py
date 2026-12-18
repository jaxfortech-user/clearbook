"""Read one condensed, single-period Profit and Loss statement from Tally."""
import logging
import re
from decimal import Decimal
from xml.sax.saxutils import escape

from app.core.tally_routing import route_tally_xml
from app.services.linked_tally import TallyGateway, txt, xml_root

log = logging.getLogger(__name__)
INCOME = ("sales accounts", "direct incomes", "indirect incomes")
COSTS = ("opening stock", "purchase accounts", "direct expenses", "indirect expenses")
GROUPS = (*INCOME, *COSTS, "closing stock")
ZERO = Decimal(0)


def _amount(text):
    value = text.strip().replace("(-)", "-").replace("- ", "-")
    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", value):
        raise ValueError("Unsupported amount in Tally Profit and Loss.")
    return Decimal(value.replace(",", ""))


def _rows(root, vertical):
    """Pair one value with each label, preserving explicit blank stock rows."""
    name, value, blank = None, None, False
    components = {"opening stock": "opening stock", "add: purchase accounts": "purchase accounts",
                  "less: closing stock": "closing stock"}

    def row():
        if vertical and name in components:
            if value is not None or blank:
                return components[name], value if value is not None else ZERO
        if value is None:
            raise ValueError("Missing amount in Tally Profit and Loss.")
        return name, value

    for node in root.iter():
        if node.tag == "DSPACCNAME":
            if name:
                yield row()
            name = _label(node)
            value, blank = None, False
        elif node.tag == "PLAMT":
            sub, main = txt(node, "PLSUBAMT"), txt(node, "BSMAINAMT")
            if not sub and not main:
                if node.find("PLSUBAMT") is not None and node.find("BSMAINAMT") is not None:
                    blank = True
                continue
            if not name or value is not None or (sub and main):
                raise ValueError("Ambiguous or multi-column Tally Profit and Loss.")
            if bool(sub) != (vertical and name in components):
                raise ValueError("Unexpected subtotal in Tally Profit and Loss.")
            value = _amount(sub or main)
    if name:
        yield row()


def _label(node):
    return " ".join(txt(node, "DSPDISPNAME").casefold().split()).removesuffix(":").strip()


def parse_profit_loss(raw):
    root = xml_root(raw)
    if root.tag != "ENVELOPE" or root.findtext(".//STATUS") == "0":
        raise ValueError("Tally did not return a valid Profit and Loss report.")
    vertical = any(_label(n) == "cost of sales" for n in root.iter("DSPACCNAME"))
    amounts, totals = {}, {}
    for name, value in _rows(root, vertical):
        if name in ("direct income", "indirect income"):
            name += "s"
        if name in GROUPS or name == "cost of sales":
            if name in amounts:
                raise ValueError("Duplicate group in Tally Profit and Loss.")
            amounts[name] = value
            continue
        total = re.fullmatch(r"(gross|nett?) (profit|loss)(?: (?:c/o|b/f|c/f))?", name)
        if not total:
            raise ValueError("Unrecognised Profit and Loss group. Check the condensed report in Tally.")
        key = "gross" if total[1] == "gross" else "net"
        signed = abs(value) if total[2] == "profit" else -abs(value)
        # Gross profit can appear twice, carried over and brought forward.
        if key in totals and (key == "net" or totals[key] != signed):
            raise ValueError("Conflicting totals in Tally Profit and Loss.")
        totals[key] = signed
    if vertical:
        # Tally's vertical export can omit the calculated gross and net lines.
        # The cost subtotal is a check, never an additional expense.
        required = {"opening stock", "purchase accounts", "closing stock", "sales accounts"}
        if not required.issubset(amounts):
            raise ValueError("Incomplete cost of sales breakdown in Tally Profit and Loss.")
        cost = amounts.pop("cost of sales")
        if amounts["opening stock"] + amounts["purchase accounts"] - amounts["closing stock"] != cost:
            raise ValueError("Tally cost of sales does not reconcile to stock and purchases.")
    elif not amounts or "net" not in totals:
        raise ValueError("Missing groups or net result in Tally Profit and Loss.")

    # Layouts can use debit-negative values or display both columns as positive.
    # Only accept an interpretation that reconciles to the native statement.
    candidates = {}
    debits = (*COSTS, "closing stock") if vertical else COSTS
    for debit_sign in ((-1,) if vertical else (1, -1)):
        rows = {k: (v * (debit_sign if k in debits else 1)) or ZERO for k, v in amounts.items()}
        opening = rows.get("opening stock", ZERO)
        purchases = rows.get("purchase accounts", ZERO)
        closing = rows.get("closing stock", ZERO)
        cogs = opening + purchases - closing
        revenue = sum((rows.get(k, ZERO) for k in INCOME), ZERO)
        gross = revenue - rows.get("indirect incomes", ZERO) - cogs - rows.get("direct expenses", ZERO)
        expenses = cogs + rows.get("direct expenses", ZERO) + rows.get("indirect expenses", ZERO)
        net = revenue - expenses
        if net != totals.get("net", net) or gross != totals.get("gross", gross):
            continue
        candidates[tuple(rows.items())] = (rows, opening, purchases, closing, cogs, revenue, gross, net)
    if len(candidates) != 1:
        raise ValueError("Tally Profit and Loss totals do not reconcile uniquely. Check the statement in Tally.")
    rows, opening, purchases, closing, cogs, revenue, gross, net = next(iter(candidates.values()))

    def lines(groups):
        return [{"name": k.title(), "amount": float(rows[k])} for k in groups if k in rows]

    return {
        "income": lines(INCOME),
        "expenses": [{"name": "Cost of goods sold", "amount": float(cogs)},
                     *lines(("direct expenses", "indirect expenses"))],
        "total_income": float(revenue), "total_expenses": float(revenue - net),
        "gross_profit": float(gross), "net_profit": float(net),
        "stock_bridge": {"opening": float(opening), "net_purchases": float(purchases), "closing": float(closing)},
    }


async def read_profit_loss(client, start, end):
    gateway = TallyGateway(client, client.tally_company, start, end)
    stage = "company_identity"
    try:
        company = await gateway.object("Company", gateway.company, ["Name", "GUID"])
        guid = txt(company, "GUID")
        if not guid or guid != (client.tally_setup or {}).get("company_guid"):
            raise ValueError("Verify the Tally company identity before reading profit and loss.")
        stage = "profit_loss_export"
        xml = (
            '<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>'
            '<TYPE>Data</TYPE><ID>Profit and Loss</ID></HEADER><BODY><DESC><STATICVARIABLES>'
            f'<SVCURRENTCOMPANY>{escape(gateway.company)}</SVCURRENTCOMPANY>'
            f'<SVFROMDATE TYPE="Date">{start:%d-%b-%Y}</SVFROMDATE>'
            f'<SVTODATE TYPE="Date">{end:%d-%b-%Y}</SVTODATE>'
            '<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT><EXPLODEFLAG>No</EXPLODEFLAG>'
            '</STATICVARIABLES></DESC></BODY></ENVELOPE>'
        )
        raw = await route_tally_xml(client, xml)
        stage = "profit_loss_validation"
        return parse_profit_loss(raw), guid
    except Exception as exc:
        log.warning("Profit report failed client=%s stage=%s error=%s", client.id, stage, type(exc).__name__)
        if isinstance(exc, TimeoutError) or "did not respond" in str(exc).lower():
            raise ConnectionError("Tally did not respond to the report. No entries were sent. "
                                  "Wait until Tally responds before requesting another report.") from exc
        raise
