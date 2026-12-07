# Accounting workflow implementation

The original controls below were implemented on 5 December 2026. The **7 December batch workflow addition** at the end describes the current local implementation and supersedes the manual monthly-document operating step. The broader review in `ai-ca-workflow-review.md` remains an acceptance reference. The batch workflow has not been pushed or deployed by this task.

## Changes delivered

| Area | Backend control | User experience |
|---|---|---|
| Access | All business HTTP routers require a signed-in user; checklist reads and writes check company ownership and item membership. Chat constrains message roles and size. Connector websocket authentication remains separate. | An active Next.js proxy protects app navigation. VAT and ageing pages use the correct stored sign-in token. |
| Openings | One persisted plan reconciles the source trial balance, party bills and inventory costs. Empty-target checks, company GUID binding, explicit audited CA approval, per-step read-back, recovery and complete opening control totals replace the old independent opening journal. | Company Tally tab has an opening/migration review panel with source attachments, CSV previews, actual item/location selection and operation history. |
| Bank | Approval no longer requires a statement match. Reconciliation checks the actual Tally bank balance, statement arithmetic, verified matches, full statement coverage and evidenced outstanding items. Same-bank duplicate matching is prevented; Contra legs are supported. Late manual clearance requires an explanation. | The bank account picker uses actual company ledgers. Outstanding payments/deposits show their amount, reason and supporting evidence before reconciliation completion. |
| Reports | Final voucher-derived reports share verified-posting filters. Tally financial snapshots use actual group hierarchy and inventory. Opening bills feed ageing, party balances and outstanding reports. Cash flow uses cash/bank legs rather than counting both credit invoices and settlements. | Reports stop with an explanation when live balances, classification or valuation are unavailable. They do not substitute a guessed final balance sheet. |
| Checklist/close | The legacy checklist API adapts the single client-period checklist. Legacy tables remain historical evidence; reset is disabled. Signed items are immutable. Close reconciles verified local GL balances to Tally and stores the sign-off evidence. Expected UAT answers are optional comparisons. | Both checklist screens show the same state. Reasons are required for reviewed not-applicable steps, errors are visible and a period-readiness panel lists blockers before sign-off. |
| PDFs | General and bank PDF extraction process all pages, with recorded coverage. The old four-page and single-page bank truncation paths are removed. An explicit 80-page limit stops the request rather than omitting pages. | Longer files within the limit are fully supplied to extraction. Files over the limit require splitting into complete documents and are not silently marked extracted. |
| VAT | Reviewed ledger/source mappings, reporting emirates, control-ledger movement checks and stable source fingerprints support preparation and separate approval. Return dates require complete accounting-period coverage; approval requires signed periods. Filing rechecks evidence and requires a company-owned acknowledgement document. | Company Periods has preparation, review and acknowledgement actions. Approved company mappings can seed the next return. Form 201 uses corrected output/input totals and emirate breakdowns. |

## Operating sequence

1. **Connect and verify the company.** Save its connector and exact Tally company, discover its GUID and review available masters. Opening dates use `BooksFrom`; financial-year dates use `StartingFrom`. They are different settings.
2. **Create/review required masters.** Reuse exact matches and confirmed company mappings. Prepare missing items in the shared company setup panel. Unknown locations are choices for a reviewer, never defaults invented by Clearbook.
3. **Prepare a single cutover plan.** Attach the original opening statements. Import the reviewed GL, bill and inventory CSVs. Review totals, actual master choices, financial-year/cutover dates and the optional paired VAT controls used for net presentation.
4. **Have an authorised CA administrator review and approve.** The preparing CA may also approve; both identities and the approval mode are audited. The approved operation writes only to an empty target company. Date alignment requires explicit approval. Inventory creates its opening asset, so the source Stock-in-Hand total is not written again as a financial ledger opening. Each balance, bill and inventory allocation is read back before completion. An interrupted plan is resumed from its existing operation, not recreated.
5. **Process monthly documents.** Continue through extraction, evidence linking, matching, preparer review, explicit CA approval and verified posting. The same authorised CA may prepare and approve a voucher; the audit records both identities and whether approval was by the preparer. Staff cannot approve, and Tally posting remains a separate action. Opening evidence and April bills do not become May invoices.
6. **Reconcile bank and subledgers.** Match real bank legs, resolve statement lines and review outstanding items with supporting documents. An unpresented cheque remains in the books. Its later clearance is a reconciliation event, not another payment.
7. **Check readiness and sign off.** Complete applicable close evidence and explanations. Run period checks to see live/local ledger differences, unposted or unverified transactions, bank coverage and incomplete steps together. CA sign-off stores a locked evidence snapshot.
8. **Prepare the tax return independently.** Use the actual complete tax period, reviewed mapping and tax-control ledgers. The underlying accounting months must be signed before return approval. An authorised CA approves, including the preparing CA; both identities are audited, and the external filing acknowledgement is recorded afterward. This does not automatically submit a return to the tax authority.

## Import formats

Amounts are decimal numbers without currency symbols or thousands separators. The server validates the entire plan before approval.

| File | Columns |
|---|---|
| Opening trial balance | `ledger,group,type,amount` |
| Opening bills | `ledger,reference,date,type,amount` |
| Opening inventory | `name,unit,godown,batch,quantity,value` |
| VAT classifications | `ledger_name,box,field,emirate` |

Opening `type` is `debit` or `credit`; bill dates must predate cutover. Opening inventory values must equal the source Stock-in-Hand debit. Party bill totals must equal their source party balance. Converted units are not assumed.

VAT `field` is `amount` or `vat`; box 0 explicitly excludes a ledger entry. Editable boxes are 1–7 and 9–10. Box 1 requires the reviewed reporting emirate. Optional `voucher_id` limits a classification to one source; optional `normal_balance` (`debit`/`credit`) supports explicitly reviewed reversal/reverse-charge classifications. Boxes 8, 11, 12, 13 and 14 are derived. Unclassified entries or unmatched control movements block approval.

Tax treatment remains a CA judgement: mapping a percentage alone is not sufficient evidence of recoverability, place of supply or reverse-charge treatment. The implementation references the [FTA VAT Returns User Guide](https://tax.gov.ae/-/media/Files/EN/PDF/Guides/VAT-Returns-User-Guide.pdf) and Tally's [opening bill-allocation object reference](https://help.tallysolutions.com/appendix/).

## Meridian Coast acceptance

The reference-event replay verifies the mathematical balance sheet and profit against the fictional fixture. This is not a live extraction/posting result.

- Source opening TB: AED 75,840 debits and credits; inventory AED 9,640.
- Stock and bills: eight items, both required physical locations, the four April bill references, preserved units and reviewed batches.
- May closing inventory target: AED 17,436.
- Bank: book AED 45,029.20; statement AED 45,218.20; difference AED 189 from the unpresented cheque.
- Profit target: AED 545; total assets and total liabilities/equity AED 71,709.50 each, with the reviewed net VAT presentation.
- May remains activity evidence only when the configured return ends in June. An incomplete return period is still blocked.

Read-only local Tally discovery found `Meridian Coast Plumbing Trading LLC`, with financial-year and books-beginning dates of 1 January 2026 and zero stock items. The source pack specifies a May cutover and an April financial-year start. The reviewed empty-company plan addresses those settings; this task did not alter them. The fixture's suffixed isolated company `Meridian Coast Plumbing Trading LLC - UAT MAY26` was not present in the discovered list.

## Verification and release boundary

Final local results: **115 backend tests passed**; the **frontend production build and TypeScript checks passed**, generating all 33 pages and the active proxy. Backend source syntax and `git diff --check` also passed. The PostgreSQL migration upgrade SQL was generated successfully with head `026_accounting_workflow`.

The backend suite covers authentication across the business HTTP surface, persisted cross-tenant/cross-client checklist isolation, shared checklist state, locked evidence, complete PDFs, opening reconciliations, mapping reuse, lost-response recovery, bank movement/difference signs, VAT mappings/totals and approval after accounting close. The persistence tests use isolated SQLite and do not claim PostgreSQL lock or migration coverage.

Frontend verification uses the production build, including TypeScript and active proxy generation. Migration head is `026_accounting_workflow`; its PostgreSQL upgrade SQL was generated successfully. The migration adds bank outstanding evidence, signed close evidence, VAT evidence and bank-account-scoped match uniqueness.

Before production sign-off:

1. Apply migrations through 026 to a disposable PostgreSQL database and exercise actual transaction/concurrency recovery. Local Docker was unavailable during this task; offline SQL is not an applied migration test.
2. Run the complete fixture in the isolated Tally company, including interrupted writes, retries, wrong-company selection, financial export shape/signs, native opening bill details and stock valuation. Metadata discovery succeeded, but later local Tally reads timed out; a live financial/posting acceptance run was not completed.
3. Independently compare actual ledger/bill/stock/bank results to the fixture and the controlled-exception cases in the review. Do not feed evaluator answers into extraction or use them to generate balancing entries.
4. Release backend and migration first, verify database readiness, then release the matching frontend. Confirm both release identifiers before interpreting screenshots.

The old separate opening-journal and opening-inventory creation endpoints deliberately reject new imports. Existing historical operations are retained for reconciliation. Never clear an opening marker or delete an operation merely to make a retry appear new. Downgrading the bank-match index after cross-bank transfers have been matched requires data review; use a reviewed forward correction or tested database restore rather than a blind rollback.

## 7 December batch workflow addition

The new **Accounting review** navigation item opens `/review`. Select a company, then upload a batch of PDFs or supported images. Opening/Office/CSV evidence remains uploadable through Documents, but is retained as evidence rather than being sent to the image extractor. The per-file limit is 25 MB. Scanned files use bounded OCR when the PDF text layer is missing or incomplete; OCR access must be configured for the application's storage and region. Partial page results cannot become ready accounting.

Existing extracted documents are prepared when that company is first opened in the review queue. **Prepare / refresh checks** explicitly refreshes that company's outstanding work and recovers legacy uploads left in processing. A new source, a corrected source, and verified posting of an original invoice schedule dependent preparation again. Neither preparation nor uploading approves or financially posts an entry.

### Review and approval contract

- The company queue has global counts, category filters and pagination. Ready for review, Needs attention and Waiting for supporting documents are separate from Preparing, Posting, verified Posted and supporting evidence. The selected source appears beside its proposed accounting on desktop, with a stacked mobile layout.
- Direction is checked against the company's source identity. Existing company party/item/unit/location/account mappings are reused. Unresolved or conflicting identities and mappings remain exceptions. A service expense does not become a stock item merely because its source has a quantity of one.
- File hashes prevent repeated identical uploads for a company. Document-reference checks distinguish exact references, parties and voucher types; an invoice named INV-1 is not a duplicate of INV-10, and different suppliers can use the same number. Payments are checked by their own source document number, rather than treating every settlement of one invoice as a duplicate.
- A read-only native duplicate check also examines matching references in the connected Tally company's books. It uses [Tally collection filters](https://help.tallysolutions.com/collection-definition-attributes/) and the documented [case conversion function](https://help.tallysolutions.com/what-are-string-functions-in-tdl/). A missing or unclassifiable export blocks posting. A purchase's internal Tally sequence is not substituted for a populated supplier reference. Identifiers that cannot be safely represented in the filter require review.
- Amounts, VAT, stock allocations, note directions, period locks, original invoices and duplicates are checked before readiness. Low-confidence supporting notes need their own source-version-bound field review. Supporting documents identifying another company or counterparty cannot be used merely because their invoice numbers coincide.
- Staff can prepare and correct unposted sources; only a firm CA administrator can approve and request posting. Up to 50 reviewed entries can be approved in one request. The explicit review confirmation and each exact reviewed version are recorded. Cached live checks expire after 15 minutes; local controls run again at approval, and posting independently checks current company identity, source/dependency controls and Tally readiness.
- Source numbers, dates, currencies, amounts, original/related references, note-reference lists and individual source lines can be corrected. Correcting an unposted source retains the previous draft as superseded and prepares a new draft. No source file or historical accounting entry is deleted. Previously approved, posted or uncertain operations cannot be silently rebuilt. An administrator can withdraw approval only before financial posting has started. A concurrent withdrawal/reapproval cannot let an older posting claim send stale accounting.
- Supporting notes and physical-return evidence can arrive before or after their invoices. Source arrival schedules another preparation. Original invoices needed by return credits must be verified as posted before the return can progress. Already allocated plans are checked against the latest evidence rather than overwritten after review.

### Worker and recovery contract

Migration **027_accounting_work_queue** adds durable extraction/preparation/post jobs, review records and file hashes. Upload records and their extraction intent commit together. Approval, its audit and posting intent commit together for each entry. A batch response reports per-entry outcomes; retrying the same reviewed request returns its existing job.

The API lifespan runs two workers by default (ACCOUNTING_WORKERS, range 1-4). Different companies can progress in parallel; other work for a company with a live lease waits. Keep one API process per connector/tunnel owner; horizontal tunnel routing requires separate infrastructure work. PostgreSQL `FOR UPDATE SKIP LOCKED`, ownership tokens, ten-minute renewable leases and per-company advisory locks coordinate claims. An expired lease can be reclaimed. Late evidence coalesces into one pending preparation per source; arrival during active preparation requests one follow-up instead of losing that change. Operations have a bounded runtime. Temporary extraction-provider failures retry up to five attempts; offline posting waits for the connector. A recent interrupted posting waits for the prior attempt's safety window, then uses the existing verified-recovery path.

An approved job retains a fingerprint of its source, resolved accounting and company connection. Changed accounting stops before posting. Changes in supporting evidence also require another review. Imported/accepted counts alone do not produce a Posted status: native read-back verification is required. A matching record already carrying this Clearbook identity is recovered through its native identity rather than created again. If an interrupted response lost that identity, recovery requires exactly one full read-back match against the approved accounting, date and company, with no other verified Clearbook voucher already owning it. Missing or ambiguous matches stop without another import. Ambiguous imports remain recovery work; an inconclusive read is never permission to create a replacement.

The legacy connector retry path excludes entries managed by the durable posting queue, including failed jobs that need human review. The SQS consumer now persists the same extraction intent before acknowledging delivery; it no longer runs a separate extractor/classifier. Health readiness checks the database revision and running worker task. The container health check uses this readiness endpoint.

### Release and acceptance

`Accounting workflow checks` runs backend regressions, a real PostgreSQL migration and six isolated-schema concurrency checks, plus the frontend production build and isolated browser checks. `Deploy Backend` now depends on that reusable workflow. Browser checks simulate API/storage/AI/Tally responses; they do not write to a real company. Local ORM tests use SQLite. The PostgreSQL suite only runs when `CLEARBOOK_TEST_POSTGRES_URL` explicitly points to a test database, and drops only its newly generated test schema.

Local verification and remaining acceptance evidence must be reported separately. Applying generated SQL to a real disposable PostgreSQL database and exercising financial posting in a live Tally company are release gates, not claims made by an offline test. A local read-only probe verified the company GUID, found no financial match for an unused reference, and found the existing Bayline purchase. This validates the native duplicate query against that company; it is not a financial posting or interrupted-import acceptance run.

Final local checks on 7 December 2026: 364 backend tests discovered, 358 passed and six opt-in PostgreSQL tests skipped; frontend production build passed; desktop/mobile browser checks passed with no page errors, including company-bound uploads, queue filters, source-line corrections, source revision checks, explicit version-bound approval, staff permissions and approval withdrawal. Migration SQL from 026 to 027 generated successfully and `git diff --check` passed. These changes have not been deployed as part of this implementation session.

Before release:

1. Commit the application, migration, tests, lockfile and workflow changes. Exclude `output/`, `tmp/`, `tally_connector/build/` and local test screenshots.
2. Require a green `Accounting workflow checks` run. It must actually execute the PostgreSQL tests, not skip them. On an isolated test database, also exercise upgrade from an existing 026 copy and confirm retained old records, duplicate hashes and rollback/restore behavior.
3. In an isolated Tally company, upload a mixed batch in reverse order. Check both invoice directions, services, goods, original invoices/credits and supporting notes. Compare ledger/bill/VAT/stock results independently to the source documents. Include an existing native Tally invoice that was never uploaded to Clearbook.
4. Test repeated uploads and approvals, a changed source after review, a low-confidence note, wrong-company connection, locked periods, insufficient stock, a connector outage and restart immediately after an import. Verify one intended financial entry, stable recovery identities and no false Posted status.
5. Deploy the backend through the existing backup-and-migration script, check `/health/ready` reports revision 027 and the intended release, then deploy the matching frontend. Confirm the new Accounting review screen is present before interpreting production behavior. Keep an operator watching unresolved verification failures and long-waiting jobs during rollout.

Foreign-currency automation remains blocked until reviewed exchange-rate support exists. Bank statements use Bank Reconciliation. Internal journals/contra documents require explicit accounting choices. Unknown classifications, missing or conflicting evidence and unsupported complex returns stay in Needs attention; the system does not invent accounts, warehouses, batches or financial entries to clear the queue. This workflow addition is not a certification of the platform's broader security, tax compliance, availability or disaster recovery.
