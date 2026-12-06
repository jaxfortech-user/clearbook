# Accounting workflow implementation

Implemented locally on 5 December 2026. This document supersedes the seven-gap implementation status in `ai-ca-workflow-review.md`; the broader review remains the design and acceptance reference. These changes have not been pushed or deployed by this task.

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
