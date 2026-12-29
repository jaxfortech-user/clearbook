"""Company-scoped, read-only onboarding projection. Approval remains server enforced."""
from collections import Counter
from app.services.linked_tally import inventory_key
from app.services.decision_engine import digest
from app.services.prefill import new_company


def readiness(proposal, catalog):
    sections = ("ledger_names", "stock_items", "units", "godowns", "stock_groups")
    known = all(isinstance(catalog.get(s), list) for s in sections)
    bound = bool(proposal.get("company_guid") and proposal.get("company") == catalog.get("company")
                 and proposal["company_guid"] == catalog.get("company_guid"))
    # Same test as the automatic setup: Tally's own built-in masters are not existing books.
    mode = "unknown" if not bound or not known else "new" if new_company(catalog, []) else "existing"
    rows, questions = [], {}
    for kind in ("parties", "items", "ledgers", "warehouses"):
        for row in proposal.get(kind, []):
            label = row.get("name") or (row.get("data") or {}).get("name") or (row.get("source") if kind == "warehouses" else None)
            if not label:
                continue
            purpose = row.get("purpose", "")
            required = (purpose == "Required by documents" or
                        (kind != "ledgers" and bool(row.get("sources") or row.get("files") or row.get("invoices"))))
            tier = "required" if required else "optional" if purpose == "Optional starter" else "recommended"
            verified = bool(row.get("match_method") in ("saved", "exact") if kind == "warehouses" else
                            row.get("action") == "Verify" and row.get("source") == "Tally" if kind == "ledgers" else
                            row.get("existing"))
            selected = bool(row.get("selected") if kind != "warehouses" else row.get("choice"))
            identity = digest([proposal.get("client_id"), proposal.get("company_guid"), kind, inventory_key(label)])
            reasons = list(row.get("review_reasons") or [])
            if kind == "warehouses" and not verified and not row.get("prefilled"):
                reasons.append("Confirm the warehouse match or creation.")
            if row.get("conflict"):
                reasons.append("Resolve conflicting identity evidence.")
            rows.append(dict(id=identity, kind=kind, label=label, tier=tier, verified=verified,
                             selected=selected, reasons=list(dict.fromkeys(reasons)),
                             sources=sorted(set(row.get("sources") or row.get("files") or []))))
            if tier == "required" and not verified and (reasons or not selected):
                questions[identity] = dict(id=identity, kind=kind, label=label,
                    prompt=f"Confirm the company setup for {label}.",
                    reasons=list(dict.fromkeys(reasons)), sources=rows[-1]["sources"])
    policy = (proposal.get("policy") or {}).get("values") or {}
    # Ask only when a required proposal depends on an unverified policy.
    for row in rows:
        if row["tier"] != "required" or row["verified"]:
            continue
        label = row["label"].casefold()
        if row["kind"] == "ledgers" and ("vat" in label or "tax" in label):
            if policy.get("tax_registered") is None or (policy.get("tax_registered") and policy.get("vat_rate") is None):
                key = digest([proposal.get("client_id"), proposal.get("company_guid"), "tax_policy"])
                questions[key] = dict(id=key, kind="policy", label="Tax configuration",
                    prompt="Confirm registration and the applicable tax rate.", reasons=[], sources=row["sources"])
    counts = Counter(r["tier"] for r in rows)
    if mode == "existing" and any(r["tier"] == "required" and not r["verified"] for r in rows):
        mode = "partial"
    return dict(version=1, mode=mode, identity_verified=bound, counts=dict(counts),
                questions=sorted(questions.values(), key=lambda r: (-len(r["sources"]), r["id"])),
                masters=rows, document_count=proposal.get("documents", 0),
                can_execute=bound and known, approval_required=True)


def impact(projection, selected_ids):
    chosen = [r for r in projection["masters"] if r["id"] in set(selected_ids)]
    return dict(masters=len(chosen), documents=sorted({s for r in chosen for s in r["sources"]}),
                unresolved_required=[r["label"] for r in projection["masters"]
                                     if r["tier"] == "required" and not r["verified"] and r not in chosen])
