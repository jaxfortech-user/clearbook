# Automatic accounting resolution and evidence intelligence

Stage A.3 extends Accounting Review. The shared panel shows conflicts, decisions, open work and informational records in every view. Open a source or compare document links. Users with approval rights can open the master review. A group represents a shared decision and retains its source IDs. Counts describe grouped actions. Do not compare them directly to raw Stage A.2 occurrences.

## Scope and acceptance checks

These 14 checks describe the implementation inferred from the Stage A.2 findings.

| Area | What to verify |
| --- | --- |
| 1. Company refresh | Existing companies receive a refresh and new activity queues a check. |
| 2. Party names | Printed names replace invalid headings in supported layouts. |
| 3. Tax identities | Missing or conflicting evidence remains visible. |
| 4. Transaction direction | Compare the company role and printed movement before supporting a link. |
| 5. Cash and bank accounts | Use printed payment evidence and keep ambiguous accounts under review. |
| 6. Settlement chains | Include partial payments, credits and refunds without allocating excess amounts. |
| 7. Bank evidence | Distinguish corroborated movements from reconciliation and live verification. |
| 8. Relationship history | Refresh suggestions while preserving reviewer decisions and detecting source changes. |
| 9. Ledger checks | Use current company-specific master evidence to reassess missing names. |
| 10. Inventory | Check item, unit, precision and warehouse mappings against company records. |
| 11. Voucher readiness | Separate supporting documents from blocked preparation and display reasons. |
| 12. Journal evidence | Compare printed ledger evidence with proposed entries. |
| 13. Consolidated review | Group related actions and provide access to sources in all three views. |
| 14. Independent labels | Reject invalid party labels and keep repaired drafts separate for review. |

The local replay used 60 hash-matched originals with draft inputs and 48 seeded vouchers. Each company produced 34 suggestions, seven supported chains and 13 corroborated movements. All voucher fields survived a downgrade and upgrade. These counts describe a test fixture. They do not measure fresh extraction accuracy or establish live posting success.

## Automation boundaries

- Migration 044_resolution_refresh queues existing companies. New records continue through the transactional markers from 043. Each worker refreshes suggestions under the same company lock as the interactive review. A concurrent source edit queues another run. The worker removes only its own generated relationship markers. Source changes invalidate reviewed decisions. Only a reviewer can confirm a link.
- Matching uses the company TRN and printed identities. Missing or contradictory evidence stays reviewable. Recognized PDF layouts support party, credit, petty cash, journal, payment account and statement recovery. Existing documents use a derived comparison view. Reviewed entries and original documents remain unchanged. Other formats can use the existing extraction and review paths.
- Settlement support requires balanced linked legs with original references, tax identity and printed amounts. Split payments can be reconstructed but multi-target splits still require review. Independent movement evidence, posted voucher matches and Tally read-back are separate. No automatic approval, ledger creation, reconciliation write or posting is authorized by a result.
- Master discovery uses a company-bound Tally read. Only a newer, unique ledger name can clear a historical missing-name finding. This does not verify its tax settings. Inventory checks use company-specific item, unit and warehouse aliases. Manual Tally setup refresh queues eligible blocked sources and drafts again. Existing approval and master verification controls remain in effect.
- A missing voucher may be expected for supporting records. Where preparation has no detailed issue, the report shows the last stage. The queue holds the underlying messages.
- The benchmark validator rejects address or heading values in party names. The offline utility creates a new draft using adjacent printed names and tax IDs on hash-matched PDFs. It never rewrites the input or signs approval. Run from backend with python -m scripts.repair_party_labels INPUT_SHEET ORIGINAL_PDF_DIRECTORY NEW_DRAFT. Review names and party roles independently before submission. Old approved reports remain historical.

## Rollout checks

Back up the database, migrate and deploy the matching API and frontend. Retire the old workers during the transition. The new worker checks for legacy reports at startup and queues missing refreshes. If older instances remain active after startup, enqueue affected companies using the documented refresh in continuous-validation.md. Monitor pending age and retries. Review the report release and compare a small sample with the live connector before general rollout.

Full-company relationship discovery uses memory proportional to candidate evidence. Test large portfolios and peak concurrent upload volume against the production database size. Check the API write latency during scans. Validate one company reconnect, one changed document, a rejected link and a master refresh in a controlled live workspace.

Revision 044 adds any missing legacy voucher columns needed by the current application. It leaves existing columns and financial values intact. Missing currency on historical entries stays unknown. Allow for a table lock when adding missing columns. Rollback to 043 queues report regeneration and preserves application columns, stored suggestions and reviewer history. The older release can still display suggestions. Recheck affected decisions after rollback.
