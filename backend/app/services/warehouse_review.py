"""Source-bound, create-only warehouse setup and reviewed mappings."""
from collections import defaultdict
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.services.linked_tally import inventory_key as key, _unique_inventory_match
from app.services.trading_details import require_xml_text


def proposals(sources, catalog, mappings, conflicts=()):
    names = sorted(set(catalog.get("godowns") or []))
    live = defaultdict(list)
    for name in names:
        live[key(name)].append(name)
    from collections import Counter
    counts = Counter(key(s) for s in sources)
    import unicodedata
    def compact(label):
        return "".join(c for c in unicodedata.normalize("NFKC",key(label)) if c.isalnum())
    variants = defaultdict(list)
    for name in names:
        variants[compact(name)].append(name)
    result = []
    for source in sorted(sources):
        mapped = mappings.get(key(source))
        matches = live.get(key(mapped or source), [])
        ambiguous = (key(source) in conflicts or len(matches)>1 or counts[key(source)]>1
                     or mapped and key(mapped)!=key(source) and key(source) in live)
        variants_here = variants.get(compact(source),[]) if not mapped and not matches else []
        ambiguous = ambiguous or len(variants_here)>1
        target = matches[0] if len(matches)==1 and not ambiguous else ""
        create = bool(not matches and not ambiguous and not mapped and key(source) not in
                      {"primary","main location","none","unknown","n/a","default","-"} and
                      any(c.isalpha() for c in source) and len(source)<=80 and all(c.isprintable() for c in source))
        suggestion = variants_here[0] if variants_here and not ambiguous else None
        if suggestion:
            create = False
        if not (suggestion or matches or ambiguous or mapped) and source.isascii():
            candidate = _unique_inventory_match(source, names, "godowns")
            if candidate and candidate.isascii() and len(live[key(candidate)]) == 1:
                suggestion = candidate
        result.append(dict(source=source, files=sorted(sources[source]), target=target,
                           suggestion=suggestion, match_method="saved" if target and mapped else
                           "exact" if target else "similar" if suggestion else None,
                           can_create=create, conflict=bool(ambiguous or (mapped and not target))))
    return result


def validate(selection, proposal, catalog):
    available = {r["source"]:r for r in proposal.get("warehouses",[])}
    seen = set()
    for row in selection:
        source, target = row["source"], row["target"]
        option = available.get(source)
        if (not option or option["conflict"] or option["target"] or key(source) in seen
                or (row["create"] and (source!=target or not option["can_create"]))
                or (not row["create"] and (target not in catalog["godowns"] or
                    sum(key(s)==key(target) for s in catalog["godowns"])!=1))):
            raise HTTPException(409,"Warehouse evidence or mapping changed. Refresh the proposal.")
        require_xml_text((source,target))
        seen.add(key(source))


def create_xml(company, name):
    require_xml_text((company,name))
    root = ET.fromstring("<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES/>"
        "</REQUESTDESC><REQUESTDATA/></IMPORTDATA></BODY></ENVELOPE>")
    ET.SubElement(root.find(".//STATICVARIABLES"),"SVCURRENTCOMPANY").text = company
    msg = ET.SubElement(root.find(".//REQUESTDATA"),"TALLYMESSAGE",{"xmlns:UDF":"TallyUDF"})
    place = ET.SubElement(msg,"GODOWN",NAME=name,ACTION="Create")
    ET.SubElement(place,"NAME").text = name
    ET.SubElement(place,"PARENT").text = ""
    return ET.tostring(root, encoding="unicode")


def verify_target(row, catalog, guid):
    if catalog.get("company_guid") != guid or catalog.get("master_warnings"):
        raise ValueError("Refresh the company identity and warehouse catalog.")
    matches = [s for s in catalog["godowns"] if key(s)==key(row["target"])]
    if matches == [row["target"]]:
        if not row["create"] and any(key(s)==key(row["source"]) for s in catalog["godowns"]):
            raise ValueError("A matching warehouse now exists. Review the alias again.")
        return True
    if matches or not row["create"]:
        raise ValueError("The approved warehouse name is missing or ambiguous.")
    return False
