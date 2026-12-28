# Stage A.9 — Policy-aware accounting automation

Company policies are scoped to the tenant, client and verified Tally company GUID. The accounting preparation and review paths check approved currency, tax, inventory and reviewed capitalization treatment. Reviewed AED conversion remains available with dated evidence. Policy revisions invalidate earlier automation grants.

The setup screen offers an explicit 30-day authorization for selected, evidence-backed ledger creations. The worker rechecks the administrator, company, policy revision, grant, current proposal and exact ledger name/group before queuing a write. Existing setup execution performs Tally readback, saves verified ledger mappings and queues affected draft preparation. Authorization can be revoked from the same screen. Voucher posting remains separately approved.

Bank, cash, fixed asset, inventory and tax master creation retain their existing review workflows. This release does not grant blanket authority to create unknown future masters. Missing evidence, conflicts, stale sources and unsupported cases remain in review. Existing verified mappings are reused by the accounting workflow.

## Release checks

Run the full accounting workflow checks, including PostgreSQL migration and concurrency tests, frontend build and review tests. Verify migration `047_automation_grants`, readiness, worker health and connector identity in staging. Test a permitted ledger in a disposable Tally company, including readback, mapping reuse, draft preparation, revocation, policy changes, duplicate prevention and a lost-response retry. Confirm sensitive masters and voucher posting remain blocked without their existing approvals. Live Tally write verification is required before production rollout.
