# Stage A.6 | Company setup and dependency closure

Base commit 723803a50d41c422c2cb0adbf8afd18e78ab02a8. The release uses the existing database schema through 045_decision_history. Report version 4 causes a scoped rebuild of older active-company reports at worker startup. No company name, tenant, filename or account number is an activation switch.

## Control boundaries and acceptance checklist

| # | Capability | Acceptance check |
|---|---|---|
| 1 | Automatic discovery | Connect a workspace as active firm staff and verify one background request. With an eligible prior work request, verify a materially changed complete snapshot triggers discovery and the same snapshot does not repeatedly schedule discovery. |
| 2 | Company setup | Compare a partial catalog, empty inventory and existing inventory. The review shows shared priorities. Open company setup to inspect the fresh combined plan. |
| 3 | Ledger dependencies | Remove a draft ledger in a test company. Verify a grouped finding with affected documents even when older workflow messages are absent. |
| 4 | Parties | Check supplier and customer direction, tax identifier conflicts, duplicate saved parties and punctuation variants. Resolve identity before creation. |
| 5 | Bank ledger | Check explicit account labels against the statement and Tally. A missing ledger requires review. Never replace an explicit label with an inferred one. |
| 6 | VAT | Check input and output direction, supported percentages, tax settings and source confidence. A proposed rate is evidence for review, never a jurisdictional determination. |
| 7 | Stock | Verify shared unit precision, groups and batch flags. Try reducing required precision at preview. Expect refusal. |
| 8 | Warehouses | Test a Unicode punctuation variant, ambiguous matches and a genuinely new location. Confirm a suggested mapping or explicitly approve creation. |
| 9 | Capitalization | Compare single-line purchases for the same normalized product and currency. Two distinct verified approvals in one company can suggest a precedent. Conflicting histories require policy review. No automatic threshold is inferred. |
| 10 | Returns | For a unique eligible return and credit link with different dates, review both dates and direction. Check existing stock movements. Separate-date posting stays blocked pending independent review. |
| 11 | Statements | Compare printed rows, balances and period. Preview builds automatically from eligible stored evidence. Save creates an unmatched reconciliation draft after live account verification. Concurrent saves should yield one draft. No external posts or paid extraction. |
| 12 | Links | Change a source, reject a competing link or introduce ambiguity before confirmation. The server rechecks batch evidence and version inside the decision transaction. |
| 13 | Closure | Approve a selected batch in a disposable Tally company. Verify child readback, catalog refresh and scoped re-evaluation. Check previously approved and posted work separately. |
| 14 | Secondary symptoms | A missing draft attaches to the actionable review finding. Independent missing drafts remain open. The underlying no-voucher count remains available. |
| 15 | Accountant guidance | Review shared requirements by affected file count, pending drafts and statement evidence on desktop and mobile. |
| 16 | Approval impact | Compare selected direct source files against the final preview. Uncertain provenance expands the scope to the company. Linked documents may also require rechecking. Changing selection clears the prior preview. |

## Operations

Before rollout back up PostgreSQL, record both active application revisions and reconcile outstanding external write jobs. Deploy matching backend and web revisions. Check API readiness, then run the read-only query as an authorized operator. For tenant-specific work add the appropriate tenant and client filters.

```sql
BEGIN READ ONLY;
SELECT c.tenant_id,c.id,v.checked_at,v.release,v.result->>'resolution_version' AS version,
       v.result->'master_health'->>'complete' AS complete,
       v.result->'setup_plan'->>'mode' AS setup_mode,
       v.result->'setup_plan'->>'blocked' AS blocked,
       v.result->'checks'->>'statement_rows_prepared' AS prepared_rows,
       v.result->'checks'->>'bank_transactions' AS reconciliation_rows,
       v.failures, EXISTS (SELECT 1 FROM validation_changes q
          WHERE q.tenant_id=c.tenant_id AND q.client_id=c.id) AS pending
FROM clients c LEFT JOIN company_validation v ON (c.tenant_id,c.id)=(v.tenant_id,v.client_id)
WHERE c.is_active AND c.tenant_id IS NOT NULL;
ROLLBACK;
```

Monitor discovery jobs, terminal failures, stale evidence and waiting work. Preview counts are not posting or reconciliation success. Existing workspaces without an eligible active actor need an authorized work request. Existing Tally guards still require an identifiable Cash ledger and matching company identity. Automatic setup retains the 500-record per source safety limit and supported units, tax and accounting types. Statements require two-decimal amounts, supported date fields, an unlocked period, a recorded original hash and one exact live bank match. Unsupported or overlapping statements require manual reconciliation. A draft never confirms a match.

If rollback is needed, pause work, inspect active external writes and reconcile their readbacks. Restore matching application builds. Previous workers regenerate their own report version. Application rollback does not reverse Tally changes or remove saved reconciliation drafts. Keep the audit trail.
