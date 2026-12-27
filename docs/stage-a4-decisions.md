# Stage A.4 — Accounting decisions and dependencies

The worker reads one tenant and company at a time. No company name, currency example, document count or test file determines eligibility. The system preserves existing accounting controls. A verified source relationship supplies evidence for draft preparation only. It grants no authority to approve, create masters, post, settle, write a bank match or sign a benchmark.

## Decisions and scope

| Area | Implementation and boundaries |
| --- | --- |
| Shared decisions | Continuous validation and preparation share identity holds, source versions and a dependency snapshot. Normal proposal, stock, period, duplicate and verified bill checks still run. |
| Persistent graph | The private company validation record contains decision_graph keyed by document ID. Each node has a source hash, version, holds, lifecycle and directed edges containing relationship type, related document, evidence state, direction, source locator and a digest. Responses exclude the graph. |
| Automatic verification | Unique eligible source links require corroborated evidence. Conflicts, rejected links and superseded evidence prevent automatic use. Human relationship states stay independent. |
| Settlements and returns | A supported invoice chain includes payments, credits and refunds. The return preview may use a unique linked draft invoice with stock details, while approval still requires verified original stock. Printed note, quantity, date, batch, unit and location safeguards apply. |
| Catalog refresh | Bound workspaces with eligible prior work can request a read after six hours. A separate leased job checks company name and GUID before saving, rejects incomplete results and rechecks the connector binding. |
| Ledger reuse | An exact local alias must match a unique live ledger, expected group and saved company catalog. Ambiguous names are surfaced. Similarity alone cannot create or select an account. |
| Inventory | Group matching item, unit, precision and warehouse findings while preserving affected documents and reasons. Multiple possible inventory decisions remain separate. |
| Dependency changes | Re-evaluate affected sources when evidence, connected vouchers or linked records change. Company-wide mapping and catalog changes can invalidate many nodes. Quiet companies receive periodic checks for aging. |
| Drafting | Automatic jobs require an active accounting user associated with previous company-scoped preparation or extraction work. Existing drafts are validated. Reviewer changes, posted records and cancelled or rejected vouchers are protected. Unattributed legacy work needs an authorized preparation request. |
| Assets | Internal-use line evidence and company ledger groups guide classification. The accountant decides capitalization. The worker imposes no universal threshold or depreciation rule. |
| Cash | Exact printed account, direction, currency and amount are required for transfer recovery. The petty-cash path checks the invoice, party and company identity. Unsupported layouts need review. |
| Fields | Existing recovery and evidence safeguards apply to unreviewed sources. Low-strength fields and original assessment reasons explain holds. OCR or absent evidence can require manual confirmation. |
| Bank | Separate independent corroboration from signed ledger matching. Count verified matches only after saved posting verification, signed amount checks, uniqueness and statement arithmetic. This screen reads saved Tally evidence. |
| Consolidation | Related inventory messages retain source IDs and counts. Settlement messages distinguish a source match from an outstanding posting check. |
| Lifecycle | Display open, partial, overdue, credit, pending and supported positions. Due dates come from available evidence. A provisional source balance is not a verified Tally balance. |
| History and recovery | Revision 045 records changed nodes and removals transactionally. Failed processing retains the queue marker. Standard job leases, bounded retries and per-company serialization apply. |

## Release checks

1. Back up the database and confirm restoration on a disposable copy. Stop older workers before upgrading to revision 045_decision_history. Deploy matching API and frontend versions together.
2. Check the public readiness response and the image SHA. For a controlled connected workspace, check resolution_version 2, the report release, last catalog sync and retry count. Check accounting_jobs for catalog_read and decision_prepare separately from the validation queue.
3. Check the exact Tally company before and after discovery. Test a disconnect, changed GUID, expired permissions, ambiguous ledger, duplicate document, rejected link, concurrent edit and retry. Confirm that an unchanged scan does not add another draft or history record.
4. Have a reviewer compare all financial decisions against originals and independent records. Check an actual verified posting and a duplicate statement before relying on reconciliation totals. Load-test the largest expected company, queue depth, lock waits, history growth and disk headroom.
5. For rollback, stop new workers, inspect pending decision jobs and preserve backups. Downgrade to 044_resolution_refresh and restore the prior application. Revision 045 preserves its history table and existing vouchers. Review pending work before allowing older workers to resume. No migration reverses financial activity.

## Read-only operational checks

Run with authorized database access. Limit any detailed drill-down to the intended tenant and company.

```sql
BEGIN READ ONLY;
SELECT v.release, v.result->>'resolution_version' AS version,
       count(*) AS reports, count(*) FILTER (WHERE v.failures>0) AS retrying
FROM company_validation v GROUP BY 1,2;
SELECT action,state,count(*) FROM accounting_jobs
WHERE action IN ('catalog_read','decision_prepare') GROUP BY 1,2;
SELECT count(*) AS history_rows, max(recorded_at) AS latest_change
FROM accounting_decision_history;
ROLLBACK;
```
