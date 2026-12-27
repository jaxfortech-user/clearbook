"""Create a separate, unapproved website answer sheet from hash-matched originals."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from app.services.resolution import invalid_party
from app.services.party_resolution import extract_text
from scripts.benchmark_schema import unique


def label_pair(text):
    # Independent of runtime direction and matching. Only adjacent printed name/ID pairs.
    lines=[s.strip() for s in text.splitlines() if s.strip()]
    pairs={}
    for i,line in enumerate(lines):
        match=re.fullmatch(r"TRN\s*:\s*([0-9]{15})",line,re.I)
        if match:
            if not i or match[1] in pairs or invalid_party(lines[i-1]) or ":" in lines[i-1]:
                return {}
            pairs[match[1]]=lines[i-1]
    return pairs if len(pairs)==2 and len(set(pairs.values()))==2 else {}


def repair(draft, originals):
    files={}
    for path in originals:
        if path.is_file() and path.suffix.lower()==".pdf":
            files[hashlib.sha256(path.read_bytes()).hexdigest()]=path
    changes=[]
    for doc in draft["documents"]:
        fields=doc["expected"]["fields"]
        sides=[s for s in ("vendor","buyer") if fields.get(s+"_name") and invalid_party(fields[s+"_name"])]
        if not sides:
            continue
        path=files.get(doc["sha256"])
        pair=label_pair(extract_text(str(path))) if path else {}
        if (not pair or set(pair)!={fields.get("vendor_trn"),fields.get("buyer_trn")} or
                any(s not in sides and fields.get(s+"_name")!=pair[fields[s+"_trn"]] for s in ("vendor","buyer"))):
            raise ValueError(f"Manual source verification required for {doc['sha256'][:12]}")
        for side in sides:
            fields[side+"_name"]=pair[fields[side+"_trn"]]
            changes.append((doc["sha256"][:12],side))
    return changes


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("sheet","pdf_directory","new_draft"):
        parser.add_argument(arg,type=Path)
    args=parser.parse_args()
    source=json.loads(args.sheet.read_text(encoding="utf-8-sig"),object_pairs_hook=unique)
    edits=repair(source,args.pdf_directory.rglob("*"))
    with args.new_draft.open("x",encoding="utf-8") as out:
        json.dump(source,out,ensure_ascii=False,indent=2,allow_nan=False)
    print(f"Changed {len(edits)} names in {len({e[0] for e in edits})} originals. Independent review required.")
