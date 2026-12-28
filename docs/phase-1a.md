# Phase 1A · Financial write controls

Local candidate based on `dd78ce4efd9165ce68d428ae9b134e8ad68abc59`. Release decision remains **hold**. The scope is the backend that dispatches via the saved Tally company. No live contact, background backfill, connector installation, policy approval, master creation or financial posting is part of this change.

## Control matrix

| # | Control | Expected behavior and where to verify |
|---|---|---|
| 1 | Authorization | Direct requests, accounting jobs and reconnects converge on `dispatch_voucher`. Check the current actor and recorded approver against the firm, role, active status and subscription. The existing single-CA approval mode remains explicit and audited. Check `posting_controls.py` and `test_opening_approval.py`. |
| 2 | Closed periods | Include the lock boundary, parent workspace, receipt and delivery days, actual XML dates, inventory movements and opening cutover. Re-read and lock the governing rows after waiting for the PC. A conflicting edit stops the write. Check `test_last_mile_authority_and_reconnect`. |
| 3 | Duplicate prevention | Compare status and revision when reserving a voucher. Serialize cooperating writers by company, check applicable native business references and remote identity, reserve linked steps, and fence finalization by attempt. A duplicate or inconclusive identity read cannot authorize a new voucher. See `vouchers.py`, `native_duplicates.py` and `test_linked_tally.py`. |
| 4 | Approval validity | Migration `048_posting_authority` adds nullable JSON. Compare the version, user ID and canonical digest of source evidence, approved accounting, destination and saved policy. Transport status changes alone do not invalidate approval. Withdrawal clears authority. Opening evidence and inventory plans have their own checks. |
| 5 | Offline queue | Queue a known pre-send outage only. Reconnect reopens a fresh session per candidate and compares the connector and revision. The accounting job queue retains ownership of its own vouchers. Revoked, changed or unbound approvals cannot be inferred from email or heartbeat. |
| 6 | Destination | Within the PC lock, require one named company with the saved GUID and the assigned connector when configured. Reject a different XML destination, ambiguous request, unclaimed voucher or voucher alteration. The legacy debug HTTP helper only accepts exports. |
| 7 | Readback | A creation response alone cannot mark success. Verify one active identity, dates, signed ledgers, relevant bills, inventory and references. Linked documents require native verification and stock continuity. Opening and transformation operations retain their dedicated readbacks. |
| 8 | Failed XML | Reject failed or ambiguous envelope status, errors, exceptions and malformed responses. An incomplete collection cannot prove absence. See `test_posting_controls.py` and `test_company_setup.py`. |
| 9 | Recovery | Reposting an ordinary voucher reconciles the existing record. An explicit retry as new requires an eligible uncertain state, waiting period and negative identity and reference checks. Linked steps already sent and missing on recovery remain held. A matching step can be adopted and previously unsent steps may continue. |
| 10 | Audit | Follow the approval and its digest, claim ID, previous state, actor, queue or blocked event, outcome and stored readback. Linked step progress and opening and inventory jobs retain separate histories. Use the attempt ID to distinguish an interruption from a new attempt. |

## Existing data and operational decisions

* Do not infer consent for legacy rows. Previously verified postings keep their evidence. For an approved or queued voucher without the snapshot, first rule out any previous send. Withdraw only an eligible unposted approval, review and approve again. Resolve the saved company identity before doing so.
* For a previous send, freeze retries and reconcile native identity, date, amounts, party and allocations. Missing proof is an unresolved incident. Historical ordinary reconciliation without a snapshot is read-only. Legacy linked attempts and opening plans lacking evidence require individual review before any further write. Do not clear their state, edit the database or assign a replacement remote ID.
* New companies use the same controls. No company names, currency codes, tax rates or assumed grant are supplied. A readable Tally identity is required. Ordinary master setup cannot carry financial openings or alter cutover dates. Independent nonfinancial setup retains its own authorization workflow.
* Database and ERP commits are separate. Local locks cannot prevent a person editing directly in Tally. The ordinary remote-ID readback covers the previous month and voucher month. Broader native reference checks rely on an available reference and a complete export. Investigate moved, renumbered or manually recreated entries before any exceptional retry.

## Before a future release

1. Reproduce the migration from a sanitized 047 database and from empty on the deployment versions. Inventory all firms, parent companies, workspaces, queue owners, in-flight attempts, unverified openings and missing GUIDs. Include suspended and archived scopes in the denial tests. Review all holds before enabling workers. Never use a live company for fault injection.
2. Use isolated Tally copies with separate credentials and no production connector. Cover two firms with overlapping company names, a parent lock, revoked access, a different connector, stale evidence, a changed policy and a new company. Exercise direct, batch, reconnect, linked invoice, transformation and opening flows. Record the exact import count and readback for each. Expect zero invalid sends, one effect for a valid operation and zero verified successes without matching evidence.
3. Interrupt before delivery, after acceptance and before local commit. Reconcile with native records and confirm another worker cannot duplicate the effect. Measure lock duration, database pool pressure and connector latency at realistic concurrency. Confirm deployments and readiness checks expect 048. Do not run mixed posting workers across the schema change.
4. For rollback, stop dispatch, preserve audit and attempt records, reconcile in-flight operations and restore an independently tested compatible application/database pair. Downgrading the migration drops approval snapshots. Never use downgrade to unlock a queue.

Phase 0 gates G02, G08, G09, G10 and G11 still require environment-specific evidence and independent sign-off. Local tests simulate ERP behavior. They cannot establish live connector compatibility, a fleet-wide census or recovery timing.
