# Stage A — Independent extraction and accounting benchmark

Run from the backend directory with the backend environment active. The benchmark reads existing application records or runs the extractor on a separate folder. It cannot approve, prepare or post vouchers. No database migration is required. The two audit digests start with the next deployment. Older documents and journals remain usable for current-state comparisons.

## Decide what is being measured

| Stage | Evidence and interpretation |
| --- | --- |
| `provider` | A fresh pass through the configured vision extractor and its normalization on the frozen files. No company memory, Tally or accounting. Sends files to the configured provider and incurs charges. |
| `first_pass` | The application's first successful extraction, including automatic recovery. Requires the original audited payload digest, same release, no declared side or corrections. Capture immediately after extraction, before preparation. Changed or historical records without proof fail coverage. |
| `current` | Database values at capture time including subsequent changes. Also scores exception codes, relationships and journals. A current score cannot establish original extraction accuracy. |

Within current mode choose one journal comparison and one relationship comparison per answer key.

* `original` requires the unchanged ledger entries, type, currency and date recorded when each voucher was generated on this release. Includes rejected proposals. Changed proposals or vouchers without proof fail the gate. A proposal can still reflect human choices made before generation. Use a fresh isolated workspace and capture before interventions to assess unattended accounting.
* `proposal` compares current ledger entries except rejected or cancelled vouchers. This supports historical data and reviewed drafts.
* `verified` compares approved entries for posted or synced vouchers with saved successful verification, timestamp and Tally ID. Use a separate key for the expected posted population. This is local evidence. An independent external audit still requires a fresh Tally export.
* `suggested` recomputes all non-conflicting candidates within this scope. Include supporting documents in the manifest. `confirmed` counts only confirmed links between in-scope sources whose saved fingerprints still match. Labels use the application's directed kind, target file hash and source locator such as `transactions.0`. An empty locator is `""`.

## Build the test set independently

1. An authorized custodian chooses original files before inspecting model outcomes. Include failures, nonposting documents, returns, partial payments, duplicates in banking rows, unusual layouts, scans, multiple currencies and cases requiring human review. Use the exact bytes from ingestion. Select one active document per hash per company. Split bundles into the same units used by the application. Keep adjudicated test files out of training, prompt examples and mapping updates. Track layout families and near duplicates across development and holdout sets.
2. Use one manifest per tenant, workspace and catalog state. For cold runs start with a clean workspace without previously learned mappings. For established runs freeze the verified company master export as of the chosen cutoff. Record the export digest, cutoff, source permissions, application commit, provider model, prompts and run settings in the protected experiment record. Labels and predictions must refer to the same accounting policy and period.
3. The preparer works from originals, independent accounting records and verified masters. A second accountant checks every answer, resolves ambiguity and records sign-off before viewing predictions. Keep identities, assignments and the approved digest in access-controlled change records. The CLI checks distinct names and a pinned digest. It cannot authenticate reviewers or establish that they were blind.
4. Use separate access permissions for the prediction process and the evaluator. Store all artifacts in an encrypted, access-restricted location outside the repository and web roots. Snapshots can contain personal, tax and ledger data. Apply company retention rules, including to failed runs and backups. Use opaque layout, cohort, revision and model IDs. Reports identify discrepancies by one-based manifest position and metric without displaying document values.

## Prepare and seal an answer key

The following PowerShell examples use environment variables for private values. Use a new output location for every run. Commands refuse to overwrite files. Restrict the folder ACL on Windows.

```powershell
python -m scripts.accounting_benchmark init --tenant $env:BENCH_TENANT --company $env:BENCH_COMPANY --dataset holdout-v1 --catalog cold --layout scan --folder $env:BENCH_INPUT --out scope.json
python -m scripts.accounting_benchmark template --scope scope.json --stage current --author $env:BENCH_AUTHOR --out draft.json
```

Edit layout per source in scope.json **before** generating the draft. Use Get-FileHash on the originals to identify each source. Only PDF, PNG, JPEG and WebP files are indexed. The scope digest covers all membership and layout assignments. A scope change requires a new template and capture.

In draft.json replace every unlabelled marker with the correct value or explicit null for expected absence. Set every table to the expected rows or an empty list. Edit assessment columns consistently for the cohort. The exact document type is mandatory. Preserve leading zeros in references. Use ISO dates, decimal strings for money, text for identifiers, folded for case-insensitive comparisons and boolean for true or false. Use original field names from the extraction contract. Do not derive extracted totals or VAT from journal entries.

For current mode set issues to unique expected issue codes, links to directed relationships, and vouchers to the expected balanced entries. Use empty arrays when none should exist. Nonposting documents with unexpected vouchers count as errors. Example voucher for a fictional company follows.

```json
{
  "kind": "Sales",
  "currency": "NZD",
  "date": "2026-01-01",
  "entries": [
    {"ledger": "Trade receivables", "side": "debit", "amount": "42.00"},
    {"ledger": "Sales revenue", "side": "credit", "amount": "42.00"}
  ]
}
```

Set journal_stage and link_stage as described above. Leave reviewer blank until sealing. Use a separate template for extraction-only runs with empty accounting lists. The optional minimum object sets pre-approved precision and recall thresholds per aggregate metric, for example `{"fields":0.99}`. Defaults are exact. Never tune gates on holdout results.

```powershell
python -m scripts.accounting_benchmark seal --scope scope.json --labels draft.json --reviewer $env:BENCH_REVIEWER --out labels.json
```

Store the printed SHA256 in the independent approval record. Digests cover canonical JSON, including schema defaults, without the file's trailing newline. Keep labels and drafts off the prediction host.

## Capture without labels

Use a restricted read-only database account and set RELEASE_SHA to the actual build identifier in the running application and evaluator. Do not enable database debug logging. The model name for database capture is operator-supplied metadata. Capture uses repeatable-read isolation, scopes every query to one company and never falls back to a filename. Use a representative bounded batch for relationship comparisons because candidate generation compares documents across the batch.

```powershell
python -m scripts.accounting_benchmark capture --scope scope.json --stage current --model $env:BENCH_MODEL --out snapshot.json
```

For original extraction replace current with first_pass and use its dedicated key. For a separately authorized paid extraction run use the following command only in the isolated prediction environment.

```powershell
python -m scripts.accounting_benchmark provider --scope scope.json --folder $env:BENCH_INPUT --allow-provider --out snapshot.json
```

Preserve the original snapshots and printed digests in write-protected storage before releasing the answer keys to the evaluator. Verify custody independently. A failed provider call stays in the denominator. Do not rerun only failed documents or discard earlier attempts.

## Score offline

```powershell
python -m scripts.accounting_benchmark score --scope scope.json --snapshot snapshot.json --labels labels.json --pin $env:BENCH_PIN --out report.json
if ($LASTEXITCODE -ne 0) { throw "Benchmark failed or inputs are invalid" }
```

Add `--baseline baseline.json` for a previous prediction snapshot on the same scope and stage. Both are rescored with the same pinned answers. Increased missing or extra counts by source, aggregate or layout block release even when another source improved.

* Exit 0 means all configured gates passed. Exit 1 means a scored failure. Exit 2 means an invalid contract, failed capture command, scope mismatch, invalid pin or file error. A successful capture alone conveys no quality result.
* Wrong values count as one miss and one extra. Correct absences are separate. Undefined ratios stay null. Exact rate includes correct absences. Use precision and recall together with counts, particularly for sparse fields. Inspect per-field metrics and layout results separately. A missing source, invalid capture or insufficient proof fails coverage regardless of thresholds.
* Bank transactions are order-sensitive. Other tables compare complete labelled rows as multisets. Ledger entries compare by source, voucher kind, currency, date, ledger, side and exact amount. Duplicate lines remain visible. Whole-voucher comparisons also check grouping. A label with an unbalanced journal is invalid.
* Confidence bins compare reported field confidence to actual exact matches for populated predictions with scores. Missing confidence is never assumed to be zero or 100 percent. Evidence strength is separate from model confidence.
* Report the denominator, exact document count, errors, excluded records, stage, catalog state and version alongside scores. An empty metric contains no evidence about that capability. Use enough independent examples per document type and layout before interpreting a pass as representative.

## Multiple companies and releases

Protect a release plan in reviewed configuration. Each named subdirectory under the evaluation folder contains scope.json, labels.json and snapshot.json. An optional baseline entry pins the canonical digest of baseline.json in that directory. Replace the sample values with real release and approved key digests.

```json
{
  "version": 1,
  "release": "candidate-commit",
  "cohorts": [
    {"name": "cold_scan", "pin": "approved-digest-for-cold-scan"},
    {"name": "established_digital", "pin": "approved-digest-for-established-digital"}
  ]
}
```

```powershell
python -m scripts.accounting_benchmark suite --plan plan.json --folder $env:BENCH_RUNS --out release-report.json
if ($LASTEXITCODE -ne 0) { throw "Release benchmark failed" }
```

All planned cohorts must be available and from the requested release. Repeated file hashes in the same catalog and scoring mode are rejected. Matched cold and established comparisons can reuse the same originals, with separate totals. Each cohort must independently pass. Adding a company requires a new scope and signed-off labels without changing application code. Keep the two historical synthetic trial packs as regression checks and add independent layouts before making production accuracy claims.
