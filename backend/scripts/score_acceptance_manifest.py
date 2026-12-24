"""Score independently labelled, locally stored extraction results. No network calls.

Manifest rows contain id, split, supplier_family, source, sha256, expected.
Predictions are a JSON object keyed by id, each containing extracted field values.
Expected keys use dotted paths, including numeric list indexes. Only labelled
fields are scored. Mark source provenance and workflow outcomes separately.
"""
import argparse
import hashlib
import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

MISSING = object()


def lookup(data, path):
    try:
        for part in path.split("."):
            data = data[int(part)] if isinstance(data, list) else data[part]
        return data
    except (KeyError, IndexError, TypeError, ValueError):
        return MISSING


def equal(expected, actual):
    if actual is MISSING:
        return False
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            value = Decimal(str(actual))
            return value.is_finite() and abs(Decimal(str(expected)) - value) <= Decimal("0.01")
        except (InvalidOperation, ValueError, TypeError):
            return False
    if isinstance(expected, str) and isinstance(actual, str):
        return " ".join(expected.casefold().split()) == " ".join(actual.casefold().split())
    return expected == actual


def validate(rows, root):
    ids, families, hashes = set(), {}, {}
    for row in rows:
        if row["id"] in ids or not row.get("expected") or not row.get("supplier_family"):
            raise ValueError("Unique IDs, supplier family and independent labels are required")
        ids.add(row["id"])
        if row["split"] not in ("development", "holdout"):
            raise ValueError("Invalid split")
        source = (root / row["source"]).resolve()
        if not source.is_relative_to(root.resolve()) or not source.is_file():
            raise ValueError("Source must be a local file under the manifest directory")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if digest != row["sha256"]:
            raise ValueError("Source hash changed")
        for mapping, key in ((families, row["supplier_family"].casefold()), (hashes, digest)):
            if key in mapping and mapping[key] != row["split"]:
                raise ValueError("Supplier family or exact source crosses splits")
            mapping[key] = row["split"]


def score(rows, predictions, split):
    strata = defaultdict(lambda: dict(documents=0, missing_predictions=0, complete=0, fields=0, matched=0,
                                     workflow_labelled=0, workflow_complete=0, false_auto_approvals=0))
    details = []
    for row in rows:
        if row["split"] != split:
            continue
        prediction = predictions.get(row["id"])
        checks = {key: equal(value, lookup(prediction, key)) for key, value in row["expected"].items()}
        group = row.get("stratum", "unclassified")
        counts = strata[group]
        counts["documents"] += 1
        counts["missing_predictions"] += int(prediction is None)
        counts["complete"] += int(all(checks.values()))
        counts["fields"] += len(checks)
        counts["matched"] += sum(checks.values())
        workflow_checks = {}
        expected_workflow = row.get("expected_workflow")
        if expected_workflow:
            counts["workflow_labelled"] += 1
            observed = (prediction or {}).get("_workflow") or {}
            workflow_checks = {key: equal(value, lookup(observed, key))
                               for key, value in expected_workflow.items()}
            counts["workflow_complete"] += int(all(workflow_checks.values()))
            if observed.get("disposition") == "auto_posted" and expected_workflow.get("disposition") != "auto_posted":
                counts["false_auto_approvals"] += 1
        details.append(dict(id=row["id"], checks=checks, complete=all(checks.values()),
                            workflow_checks=workflow_checks))
    return dict(split=split, strata=dict(strata), documents=details)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--predictions", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--split", choices=("development", "holdout"), default="holdout")
    args = parser.parse_args()
    rows = json.loads(args.manifest.read_text(encoding="utf-8"))
    validate(rows, args.manifest.parent)
    predictions = json.loads(args.predictions.read_text(encoding="utf-8"))
    result = score(rows, predictions, args.split)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
