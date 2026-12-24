# Bookkeeping coverage matrix v1

Scope is UAE/AED and reviewed USD transactions. This is a release evidence
register. Eligibility always requires source, company, accounting and native
verification checks. No customer company receives test postings.

| Workflow | Current handling | Evidence | Remaining acceptance |
| --- | --- | --- | --- |
| Goods and service sales/purchases | Review then post | Synthetic native verification; supplied pack manifests | Independent real supplier layouts and service ledger decisions |
| Credit/debit notes and physical returns | Review original and quantities | Native partial customer/supplier returns | Ambiguous references, split returns and real warehouse cases |
| Receipts, payments, contra, petty cash, bank fees | Review then post | Common synthetic acceptance and pack manifests | Real mixed remittances and cash evidence |
| Bank statements | Reconcile separately | Synthetic statement arithmetic and duplicate test | Bank-specific formats, unmatched lines and opening balances |
| Purchase orders, delivery and receipt notes | Supporting evidence | Source linking and workflow tests | Real partial deliveries and conflicting references |
| VAT inclusive, mixed, exempt, reverse charge | Reviewed tax treatment and accounts | Synthetic tests, native reverse-charge readback | Real tax evidence, eligibility and exceptions |
| Discounts, freight, imports | Reviewed allocations | Synthetic native discount/import checks | Real customs documents and complex allocations |
| Advances and retention | Reviewed linked transactions | Synthetic native application and release | Refunds, cancellations, construction WIP |
| USD invoices and settlements | Reviewed dated rates, AED posting | Synthetic native gains/losses and bill balances | Native USD subledger and period-end revaluation |
| Manufacturing, assembly, disassembly, scrap | Reviewed explicit stock plan | Three native stock journals | Saved BOMs, overhead, serials, real batch/expiry and transfers |
| Arabic/bilingual, scans, handwriting | Source evidence and manual review when uncertain | Synthetic typed Arabic; limited OCR test | Genuine handwriting and varied poor scans |
| Large PDFs and mixed bundles | Bounded extraction and reviewed page ranges | Synthetic nine-page and two-child tests | Real large multi-supplier bundles |
| Other currencies, tax systems and industries | Hold for review | No broad acceptance | Jurisdiction and industry-specific validation |

## Evidence rules

The previous extended run used 36 synthetic documents, 895/918 raw field
matches, 30 verified financial entries and three stock journals in Jaxfor Test
Trading LLC. It is not an estimate of real-world accuracy. Repeated header
fields contribute to that count. Existing VAT masters were preserved.

The Cedar Kite and Juniper Cove packs are fictional exercises. Their transaction
manifests are evaluator-only. The Cedar set is a candidate holdout and must be
retired from holdout use once its results influence fixes. The Juniper set is
development data. Neither proves genuine supplier diversity. Exact source hashes
are checked across splits, but shared templates and supplier families still need
independent review. Bank statements use their own extraction and reconciliation
path and must be scored separately.

## Real-document acceptance

1. Obtain permission for each source and its intended processing destination.
   De-identify where possible. Record provenance, supplier family, layout,
   language, quality, pages, currency and document type.
2. Split by supplier/layout family and time before tuning. Keep the final set
   inaccessible to developers until a release candidate is frozen. Check hashes
   and near-duplicates across splits.
3. Have an accountant independently label printed fields, every line, expected
   ledger entries, tax treatment, stock movements, links and expected holds.
   Resolve disagreements before scoring. Keep labels outside extraction inputs.
4. Measure field exact match, complete-document correctness, false automatic
   approvals, review rate and coverage by stratum. Include errors and abstentions
   in denominators. Report sample sizes and uncertainty for every stratum.
5. In the dedicated test company, map identities to test masters, review
   accounting proposals, post, read back native entries and balances, retry
   without duplicates, and verify pre-existing records remain unchanged.
6. Release only the validated scope after accountant sign-off and operational
   recovery checks. Track failures in a supervised pilot and revalidate each
   material change against a fresh holdout.

## Running the supplied-pack catalog

From the backend directory, run

```powershell
.\venv\Scripts\python.exe -m scripts.coverage_benchmark --output ../output/pdf/coverage-v1
```

This creates a source-hashed catalog offline. The optional `--extract` and
`--allow-send-fictional-packs` flags send the selected pack to the configured
AI provider. Obtain explicit authorization for each pack and destination first.
Use `--split candidate_holdout` for Cedar Kite. The manifest-based score covers
only listed header fields and gross values. It does not score line accuracy,
bank reconciliation, posting eligibility or native posting.

Existing live validation uses a disposable local database and a pinned company
GUID. See `output/pdf/extended-bookkeeping/VALIDATION.md` for the tested native
cases and their limitations. Real-document end-to-end acceptance remains open
until independently labelled real sources and their approved test mappings exist.

## Local real-document scoring

Store the manifest beside the permitted source files. Each row contains an
independent label set and source hash. Use JSON numbers for monetary tolerance
checks and include line counts as explicit labels when available. For example

```json
[
  {
    "id": "example-001",
    "split": "holdout",
    "supplier_family": "supplier-a-layout-1",
    "stratum": "purchase/digital/AED",
    "source": "sources/example-001.pdf",
    "sha256": "<actual SHA-256>",
    "expected": {
      "document_number": "INV-001",
      "total_amount": 105.00,
      "line_items.0.quantity": 2
    },
    "expected_workflow": {
      "disposition": "review",
      "native_verified": false
    }
  }
]
```

Provide a JSON object keyed by ID containing the extracted fields. Include
`_workflow` with observed disposition and independently verified accounting
outcomes when available. Missing predictions count as failures. Workflow labels
can include dotted paths to ledger amounts, stock quantities and native
verification results. Record the source authorization and accountant sign-off
outside the scoring input. The scorer makes no network calls.

```powershell
.\venv\Scripts\python.exe -m scripts.score_acceptance_manifest --manifest <manifest.json> --predictions <predictions.json> --output <scores.json>
```
