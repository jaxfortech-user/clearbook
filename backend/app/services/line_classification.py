"""Shared, conservative line classification for setup and voucher preparation."""
import re

UNIT_GROUPS = (
    ("Pcs", "pc", "piece", "pieces", "no", "nos", "number", "numbers"),
    ("kg", "kgs", "kilogram", "kilograms"), ("g", "gm", "grams"),
    ("L", "lt", "ltr", "ltrs", "litre", "litres", "liter", "liters"),
    ("m", "mtr", "mtrs", "meter", "meters", "metre", "metres"),
    ("Roll", "rolls"), ("Pack", "packs"), ("Bag", "bags"),
    ("Box", "boxes"), ("Set", "sets"), ("Ream", "reams"),
    ("ml",), ("unit", "units"), ("ctn", "carton", "cartons"),
    ("sheet", "sheets"), ("drum", "drums"), ("can", "cans"),
    ("sqft",), ("ton", "tonne"),
)
SERVICE_UNITS = {"job", "jobs", "service", "services", "month", "months", "hour", "hours", "hr", "hrs", "visit", "visits", "day", "days", "week", "weeks"}


def stock_identity(line):
    """Separate printed identifiers from product words without splitting dimensions."""
    label = str(line.get("description") or line.get("name") or "").strip().casefold()
    codes = {str(line[k]).strip().casefold().replace("_", "-")
             for k in ("sku", "item_code", "product_code") if line.get(k)}
    match = re.fullmatch(r"([a-z]{1,8}[-_]?[a-z0-9]{1,16})(?:\s+(?:[/|]\s*)?(.+))?", label)
    if match and re.search(r"\d", match[1]):
        codes.add(match[1].replace("_", "-"))
        label = match[2] or ""
    return codes, tuple(re.findall(r"\w+(?:[./]\d+)?", label))


def same_stock_code(left, right):
    """A shared SKU needs compatible descriptions or a code-only label."""
    codes, words = stock_identity(left)
    other, target = stock_identity(right)
    if len(codes) != 1 or codes != other:
        return False
    short, long = sorted((words, target), key=len)
    return (not short or short == long or
            (len(short) >= 2 and long[-len(short):] == short
             and len(long) == len(short)+1 and long[0].isalpha()))


def stock_label(line, source_text):
    """Carry a separate SKU into setup and voucher matching only if printed beside the item."""
    name = str(line.get("description") or "").strip()
    codes, _ = stock_identity(line)
    if not name or len(codes) != 1 or stock_identity({"name": name})[0]:
        return name
    code = str(line.get("item_code") or line.get("product_code") or line.get("sku") or "").strip()
    if not re.fullmatch(r"[a-zA-Z]{1,8}[-_]?[a-zA-Z0-9]{1,16}", code) or not re.search(r"\d", code):
        return name
    printed = " ".join(str(source_text or "").split())
    pattern = r"(?<![\w-])" + re.escape(code) + r" (?:[/|] )?" + re.escape(" ".join(name.split())) + r"(?!\w)"
    return f"{code} {name}" if re.search(pattern, printed, re.I) else name


def canonical_unit(value):
    value = str(value or "").strip()
    return next((group[0] for group in UNIT_GROUPS if value.casefold() in {v.casefold() for v in group}), value)


def physical_unit(value):
    return any(str(value or "").strip().casefold() in {v.casefold() for v in group} for group in UNIT_GROUPS)


def line_kind(line):
    if not isinstance(line, dict):
        return "unknown"
    description = str(line.get("description") or "").casefold()
    # A product name alone never proves capitalisation. Require explicit use.
    if re.search(r"\b(?:fixed asset|workshop asset|office asset|capital equipment|for (?:own|internal) use)\b", description):
        return "asset"
    unit = str(line.get("unit") or line.get("per") or "").strip().casefold()
    if unit in SERVICE_UNITS:
        return "service"
    if re.search(r"\b(?:labou?r|consulting|consultation|repair service|maintenance service|courier service|service charges?|shipping charges?|delivery charges?|freight charges?)\b", description):
        return "service"
    # Kits, boxes and other physical products can legitimately contain words
    # like service, repair or delivery. Physical units take precedence here.
    if physical_unit(unit):
        return "stock"
    if re.search(r"\b(?:labou?r|consulting|consultation|freight|courier|rent|utilities|electricity|maintenance|repair service|service charge|shipping charge|delivery charge)\b", description):
        return "service"
    return "unknown"

# A labelled suffix can appear inside a single description cell in PDF tables.
_STOCK_SUFFIX = re.compile(
    r"(?P<name>.+?)\s*/\s*(?P<unit>[\w.]+)\s*/\s*(?:batch|lot)\s*[:#]?\s+(?P<batch>[\w.-]+)$",
    re.I,
)


def split_stock_description(line):
    label = " ".join(str(line.get("description") or "").split())
    match = _STOCK_SUFFIX.fullmatch(label)
    if not match or not physical_unit(match["unit"]):
        return line
    unit = canonical_unit(match["unit"])
    for field in ("unit", "per"):
        if line.get(field) and canonical_unit(line[field]).casefold() != unit.casefold():
            raise ValueError(f"Confirm the unit for {match['name'].strip()}.")
    if line.get("batch") and str(line["batch"]).strip() != match["batch"]:
        raise ValueError(f"Confirm the batch for {match['name'].strip()}.")
    return {**line, "description": match["name"].strip(), "unit": unit, "per": unit,
            "batch": match["batch"]}


def printed_batch(line, source):
    # Require the product, unit and labelled lot together in the source row.
    name, unit, batch = (str(line.get(k) or "").strip() for k in ("description", "unit", "batch"))
    if not all((name, unit, batch)):
        return False
    pattern = (re.escape(name) + r"\s*/\s*([\w.]+)\s*/\s*(?:batch|lot)\s*[:#]?\s+"
               + re.escape(batch) + r"(?![\w.-])")
    return any(canonical_unit(m).casefold() == canonical_unit(unit).casefold()
               for m in re.findall(pattern, source, re.I))
