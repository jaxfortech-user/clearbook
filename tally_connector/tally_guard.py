"""Company exports are limited to explicit scalar fields at both transport boundaries."""
import re
import xml.etree.ElementTree as ET

POLICY_SCALARS = ("BaseCurrencyCode", "BaseCurrencyISOCode", "CurrencyFormalName",
                  "VATRegistrationEndDate", "VATDeregistrationDate", "VATRegistrationNo",
                  "VATApplicableFrom", "VATRegistrationType")
FIELDS = {field.lower() for field in POLICY_SCALARS} | set("""name guid booksfrom startingfrom istrackingon basecurrencyname
basecurrencysymbol basecurrencyformalname currencyname countryname
vatregistrationstatus vatregistrationnumber vatstandardrate vatregno
vattrn trn isvatenabled vatregistrationdate vatregdate""".split())


def validate_export(xml):
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.I):
        raise ValueError("Unsupported XML declaration")
    if not re.search(r"<(?:\w+:)?(?:TYPE|SUBTYPE|REPORTNAME|ID)\b", xml, re.I):
        return
    try:
        root = ET.fromstring(re.sub(r"&#0*4;", "", xml))
    except ET.ParseError as exc:
        raise ValueError("Invalid Tally XML") from exc
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1].upper()
    if (root.findtext("./HEADER/TALLYREQUEST") or "").strip().lower() in ("import", "import data"):
        return
    for node in root.iter():
        if node.tag in ("ID", "REPORTNAME") and (node.text or "").strip().casefold() in (
                "company", "companies", "list of companies", "company collection") and (
                root.findtext("./HEADER/TYPE") or "").strip().lower() != "object":
            raise ValueError("Unrestricted company export blocked")
        if node.tag not in ("TYPE", "SUBTYPE") or (node.text or "").strip().casefold() != "company":
            continue
        if node.tag == "SUBTYPE":
            lists = root.findall("./BODY/DESC/FETCHLIST")
            if (len(lists) != 1 or not (root.findtext("./HEADER/ID") or "").strip()
                    or (root.findtext("./HEADER/TYPE") or "").strip().lower() != "object"
                    or len(root.findall("./HEADER/SUBTYPE")) != 1 or root.find(".//TDL") is not None):
                raise ValueError("A named company and explicit fields are required")
            fields = list(lists[0])
        else:
            parents = [c for c in root.iter("COLLECTION") if node in c]
            if len(parents) != 1 or any(c.tag not in ("TYPE", "FETCH") for c in parents[0]):
                raise ValueError("Unsafe company collection")
            fields = parents[0].findall("FETCH")
            if len(fields) != 1 or (fields[0].text or "").strip().lower() != "name":
                raise ValueError("Company lists are restricted to names")
        if not fields or len(fields) > len(FIELDS) or any(
                f.tag != "FETCH" or f.attrib or len(f) or (f.text or "").strip().lower() not in FIELDS
                for f in fields):
            raise ValueError("Unrestricted company export blocked")
