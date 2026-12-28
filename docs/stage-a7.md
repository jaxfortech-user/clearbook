# Stage A.7 · Accounting review and dependency closure

This release builds on Stage A.6. It uses the existing database schema, accounting queue, company setup batches, source reviews and audit events. The continuous validation worker queues active companies with older reports on startup. New companies use the existing change queue. The report version is 5. The web application hides older and dirty reports until processing completes.

## What to verify

1. Missing ledger names retain their spelling from company mappings, journal entries or review evidence. Comparison remains case-insensitive.
2. Legacy workflow codes lose the repeated review suffix. Recognized stock, warehouse and split return decisions have specific codes. Unknown messages remain visible.
3. For findings with originals, occurrences counts distinct document IDs. Events records the number of constituent findings before symptom folding. A single finding can cover many documents. Counts by severity are counts of grouped findings.
4. Shared inventory requirements group by normalized name and unit. The review lists all locations including unassigned locations. Different units, insufficient stock and independent conflicts remain separate.
5. The separate missing draft list includes originals with a review blocker and those still awaiting preparation. Supporting records have their own status. These totals overlap the grouped findings and should never be added to them.
6. For a purchase containing only internal-use asset lines, a company administrator opens the original and records the treatment, exact ledger and policy basis in accounting terms. Saving supersedes eligible old drafts and requests preparation. The ledger must be in Fixed Assets for capitalization or Direct Expenses or Indirect Expenses for expense treatment. The source hash, company identity, journal and live chart are checked. A prior pattern is only a suggestion. Mixed purchases and custom subgroups require separate accountant review.
7. Bank rows awaiting save, saved rows and matches to verified postings are distinct. The automatic path requires a current company catalog, an active prior preparation or extraction actor, a named bank ledger, an independently reproducible PDF text table with the same holder, AED currency, period, movements and balances, and no conflicting source or overlapping draft. Live company and bank verification precede saving. Existing or archived drafts for that original block automatic recreation. Automatic saves are local, unmatched, audited drafts. They cannot create a master, match a transaction or post to Tally. Other formats require manual review. A failed automatic check exposes the manual path when eligible.
8. Compare the latest discovery and setup job with the latest approved batch for the linked company GUID. Only verified children belonging to that company count toward progress. A completed discovery is a read. An approved batch can cover a subset of requirements. Review the refreshed catalog and remaining blockers before any further approval.

## Rollout and recovery

Deploy the backend and worker together before releasing the frontend. Avoid mixed worker versions. Older workers cannot process statement_draft jobs or validate the new accounting terms. Check the backup, release SHA and readiness endpoint. The first refresh may queue eligible unmatched bank drafts for existing companies. Use a controlled company first and check that the audit event statement_draft_created contains the correct actor, document, row count and automatic flag.

Run the following read-only query with an authorized database account. Bind the tenant and client IDs using psql variables.

```sql
BEGIN READ ONLY;
SELECT v.checked_at, v.failures,
       v.result->>'resolution_version' AS version,
       v.result->'checks'->>'without_voucher' AS missing,
       jsonb_array_length(v.result->'setup_plan'->'missing_drafts') AS listed,
       v.result->'checks'->>'statement_rows_prepared' AS awaiting_save,
       v.result->'checks'->>'bank_transactions' AS saved,
       v.result->'checks'->>'bank_matches' AS verified_matches,
       EXISTS (SELECT 1 FROM validation_changes q
               WHERE (q.tenant_id,q.client_id)=(v.tenant_id,v.client_id)) AS pending
FROM company_validation v
WHERE v.tenant_id=:'tenant_id' AND v.client_id=:'client_id';

SELECT action,state,count(*) FROM accounting_jobs
WHERE tenant_id=:'tenant_id' AND client_id=:'client_id'
  AND action IN ('master_discovery','master_setup','statement_draft')
GROUP BY action,state;
ROLLBACK;
```

Missing numeric counters represent zero when a fresh report exists. Investigate failed checks, unresolved periods and company identity changes before retrying. Reconnect Tally and open the correct company for connection waits. Verify an existing draft before any manual retry. Never edit validation JSON or job states to force a pass. If rollback is necessary, pause workers and account for new jobs and reviewed terms first. Preserve saved drafts, source decisions and audit records. Prefer a compatible forward fix once reviews have been saved.

## Acceptance checks before broad release

Use representative companies with different charts, duplicate ledger names across companies, different units, ambiguous warehouses, mixed invoices, closed periods and disconnected connectors. Confirm that a ledger moved to another group prevents approval and that a changed source requires review again. Verify that manual and automatic saves racing for one period cannot create duplicate rows. Check the exact Tally company and its ledger read-back with a connected trial instance before enabling production use. Local simulated Tally responses cannot establish live connector compatibility.
