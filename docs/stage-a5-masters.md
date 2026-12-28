# Stage A.5 | Autonomous master intelligence and recovery

This update builds on revision 045_decision_history. It uses the existing company setup, accounting jobs, validation queue, review decisions and audit records. No database migration is required. Apply to the Stage A.4 base e9b9e001519929a713ff61c8816908b1893f8c75.

## Coverage and acceptance checks

| # | Capability | What to verify |
|---|---|---|
| 1 | Shared discovery | Pair, reconnect and refresh the same company. Compare the company name, GUID and connector in its saved catalog. |
| 2 | Completeness | An inventory-only snapshot still needs ledger discovery. |
| 3 | Independent freshness | Expire one section. Verify ledgers, stock items, units with precision, warehouses and stock groups have independent timestamps. |
| 4 | Last verified evidence | Interrupt discovery. An automatic incomplete export must leave the stored snapshot intact. A partial manual refresh can retain scoped prior evidence separately under last_verified. |
| 5 | Reconnect recovery | Disconnect and restore the assigned PC, then open the company. Only its eligible waiting work should wake. |
| 6 | Connection waits | Confirm that connection waits preserve the attempt budget. Never replay an uncertain Tally write as a discovery job. |
| 7 | Decision waits | While validation is pending the worker waits for evidence. A superseded decision should finish without preparing an old version. |
| 8 | Missing versus unavailable | Disconnect the ledger export. Verify an unavailable chart cannot establish that an individual ledger is absent. |
| 9 | Ledger reuse | Test explicit mappings, a unique equivalent ledger, collisions and group mismatches. Ambiguity must require review. |
| 10 | New and existing books | Compare a verified empty inventory, partial export and populated stock list. Empty inventory alone is valid. |
| 11 | Master proposals | Review company proposals together and check stock, group, unit, precision, warehouse and ledger requirements against evidence. |
| 12 | Controlled creation | Use the existing reviewed master workflow. Check prerequisite ordering and live readback before accepting completion. Discovery grants no write approval. |
| 13 | Re-evaluation | Verify completed master work requests fresh evidence. A changed decision may schedule preparation. A timestamp-only refresh must leave the decision version unchanged. |
| 14 | Persistent mappings | Reopen the workspace and verify saved ledger mappings against live names and groups. Repeat in a different tenant with similar names. |
| 15 | Readiness | Inspect source, master and accounting holds in the decision graph. A readiness label alone cannot approve a voucher. |
| 16 | Root causes | Multiple reviews waiting on one chart should share a finding while each affected document retains its hold. |
| 17 | Health | Compare Settings → Tally PCs with Accounting Review. Check PC, Tally, open company, individual section dates, last refresh and pending work. |
| 18 | Recovery history | Check reconnect requests and terminal catalog refresh events in the audit log, job state and decision history. |

## Rollout and operations

Back up the database and record the running API and web revisions. Test with a disposable Tally company before rolling out. Deploy the API and web build together. Verify readiness and migration head. Existing reports are queued for version 3. New workspaces use the same rules, without a company allowlist. The first connection must establish a company identity. For a workspace without an eligible active staff or administrator work request, run an authorized company discovery. Never substitute another tenant's identity.

The freshness window is six hours. The periodic sweep looks for incomplete connected-company reports older than 30 minutes and complete reports with expired sync times. A connection wait normally retries after two minutes, a validation wait after ten seconds. A reconnect can wake waiting jobs earlier. Unavailable dependencies may remain waiting indefinitely. Investigate repeated waits, failed validation, changed GUIDs and ambiguous charts. Verify the selected company in Tally and refresh from company setup. The ledger export still requires a Cash ledger. Review unsupported charts manually.

Run this read-only check as an authorized operator. Scope by tenant and client when investigating individual records.

```sql
BEGIN READ ONLY;
SELECT c.tenant_id, c.id, v.checked_at, v.failures,
       v.result->>'resolution_version' AS version,
       v.result->'master_health'->'missing' AS missing,
       v.result->'master_health'->'stale' AS stale,
       EXISTS (SELECT 1 FROM validation_changes q
               WHERE q.tenant_id=c.tenant_id AND q.client_id=c.id) AS pending
FROM clients c LEFT JOIN company_validation v
ON v.tenant_id=c.tenant_id AND v.client_id=c.id
WHERE c.is_active AND c.tenant_id IS NOT NULL;
ROLLBACK;
```

Before signing off, check live company identity, reconnect, closed-company handling, empty and populated inventories, custom mappings and duplicate prevention. Use authorized test books for master creation and readback. Do not infer posting accuracy from catalog completeness. If recovery regresses, pause workers, inspect active write leases and reconcile outstanding Tally operations before reverting the application versions. Preserve audit evidence. A database restore cannot undo external Tally writes.
