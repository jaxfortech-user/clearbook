# Clearbook workflow review and Meridian Coast acceptance plan

Implementation follow-up: see [accounting-workflow-implementation.md](accounting-workflow-implementation.md) for the seven-gap changes, verification and remaining live acceptance gates. The findings below describe the reviewed baseline.

Review date: 5 December 2026. Scope: current local frontend and backend, including uncommitted company-setup changes. This is an implementation review and target operating workflow, not certification of the deployed application or a completed live Tally test.

## Finding

Clearbook has useful foundations: document extraction, party-role resolution, draft vouchers, separate preparation and approval, company-scoped inventory matching, linked delivery/receipt posting, retry recovery and Tally read-back checks. It does not yet provide one dependable end-to-end accounting close. Several modules use different records, status definitions and completion rules. Some rules also block legitimate accounting events.

The recurring inventory errors are one symptom. A verified company setup must precede transaction processing, but setup alone will not resolve opening subledgers, bank reconciliation, reporting or period-close gaps. The product needs a company-and-period workflow with common accounting evidence and shared backend gates.

### Review coverage and limits

- Inventoried 126 application source files and 145 API/websocket handlers; traced the critical paths through company setup, documents, vouchers, Tally integration, parties, opening balances, bank reconciliation, reports, periods, checklists and chat, and their corresponding frontend screens.
- Inspected the Meridian Coast May 2026 ZIP, extracted its PDF text and structured references, and visually checked the opening trial balance and unpresented-cheque schedule.
- Findings below distinguish directly visible code defects from integration risks requiring a live contract test. This was not a line-by-line proof of every branch, a penetration test or a production-environment audit.
- No Tally writes or deployment were performed for this review. Existing local application changes were preserved. Earlier unit/build checks do not establish that this whole business workflow passes.
- The fixture's `99_Evaluator_Only` folder is an independent comparison oracle. It must never be uploaded as source evidence, used to generate entries, or used to make an incorrect posting appear to reconcile.

## One operating workflow

The persistent workspace is **Tenant → Client → verified Tally company GUID → accounting period**. Every screen, request, import, background job and report must carry that scope. Tax returns have their own return period and status; they are not interchangeable with a bookkeeping month.

```mermaid
flowchart TD
    A[Company identity and accounting setup] --> B[Verified opening balances and subledgers]
    B --> C[Document inbox and classification]
    C --> D[Financial events linked to supporting evidence]
    D --> E[Automatic matching and consolidated exceptions]
    E --> F[Preparer review and separate CA approval]
    F --> G[Durable posting and Tally verification]
    G --> H[Bank, bills, stock and control-account reconciliation]
    H --> I[Adjustments and financial reports]
    I --> J[CA sign-off and locked monthly close]
    J --> K[Separate tax workpaper and filing workflow]
```

### 1. Set up the company once

Confirm legal identity, currency, financial year, books-beginning date, onboarding cutover date, tax configuration, valuation policy and exact Tally GUID. Discover ledger groups, party ledgers, bank accounts, cost centres, items, units, godowns, batches and feature capabilities. Show when discovery last succeeded and whether the response is complete.

Distinguish an unreachable company, an invalid export, a confirmed empty company and a missing equivalent master. None should silently become an empty dropdown. Connection health is separate from inventory readiness, accounting readiness and period readiness.

Reuse exact unique matches and previously confirmed mappings within the same company GUID. Present uncertain matches once in a company-wide exception list. Keep original source names alongside canonical Tally identities. Master creation is a reviewed setup operation with a persisted plan and read-back verification; ordinary posting must not guess or create accounting masters.

For Meridian Coast, the full source setup requires eight SKUs, Metre/Pcs/Box units, Main Warehouse and Secondary Store, the stated batch treatment, the bank ledger and three named cost centres. Configuring just the two items in the first invoice is incomplete. Mapping Main Warehouse to Main Location requires an explicit decision that those locations are equivalent; the second source location cannot disappear.

### 2. Establish opening balances and subledgers

Offer two explicit modes: books inception and migration at a reviewed cutover date. Do not change Tally's historical books-beginning date to satisfy an importer.

One opening plan must reconcile general-ledger balances, party bill references and ageing dates, stock quantities and costs by location/batch, bank/cash, fixed assets and tax controls. Persist the approved plan before external writes. Read before retrying, resume partial operations and prevent duplicate openings. Define and verify how Tally inventory opening values affect the general ledger so that stock is not counted twice.

Meridian Coast's opening statement is **balances brought forward at 1 May 2026**, with debit and credit totals of **AED 75,840**. Opening inventory is **AED 9,640**. Four April invoices support opening receivables/payables; they are not new May sales or purchases. Those original bill references must remain available for May settlements.

### 3. Classify documents before proposing entries

Separate setup evidence, opening evidence, current-period financial documents, physical movement notes, purchase orders, bank evidence, close evidence and exceptions. Preserve originals and dates. Detect exact file duplicates and business duplicates using company, party identity, document type, reference, date and amount; an invoice number alone is insufficient.

Create one financial event with all relevant evidence. An invoice, its delivery notes, payment advice and bank statement are not four copies of the same expense or sale. Purchase orders are supporting commitments, physical notes affect inventory, invoices affect financial accounting, and settlements clear bills. Opening support belongs to the cutover record.

AI proposes extraction, classification and links. Store field evidence, confidence, model/extraction version and reviewer corrections. Low confidence, conflicting parties and out-of-period documents go to explicit review. A source document cannot instruct the system to bypass controls.

### 4. Match and validate as a complete transaction

Resolve company, party, financial ledgers, cost centres, stock item, compatible unit, location and batch. Check totals, tax arithmetic, duplicate identity, original invoice for returns, bill allocations and source quantities. Reconcile all delivery/receipt allocations to invoice quantities while preserving each note's date and dispatch details. Check stock availability at each movement date and location, including approved openings and earlier receipts.

Show all blocking issues together with a useful next action. Confirming a company mapping should resolve every applicable pending record, not require editing each allocation separately. Changed mappings or evidence must invalidate affected approval and posting plans.

For invoice **MC-SI-2605-001**, the three delivery notes allocate pipe quantities **40 + 35 + 25 = 100 Metre** and elbows **20 + 20 + 20 = 60 Pcs**. The financial invoice is **AED 1,585.50**, including **AED 75.50 VAT**. Each physical movement occurs once. The service invoice **MC-SI-2605-007** has no inventory requirement.

### 5. Review and approve

The preparer reviews evidence and exceptions, then submits an immutable revision. A different CA approves that revision. All document-created and bank-created drafts must have an authenticated maker or a recorded system origin plus responsible preparer. Role, tenant, company, period and revision checks are backend requirements.

Approval means the transaction is valid and authorised. It does not mean it already exists in Tally, nor that every cheque has cleared the bank. Use one backend readiness result for the UI, approval, queue and posting controls to avoid inconsistent decisions.

### 6. Post in dependency order and verify

Persist job identity, approved revision, company GUID, dependency plan and each step before sending. Use stable external identities and read-before-retry recovery. Post openings and prerequisite physical movements before dependent transactions, rather than ordering solely by upload time. Preserve movement dates when posting later.

Use the selected linked-note policy consistently so that an invoice does not move stock a second time. Verify both financial and stock effects in the intended company. Display per-note and per-invoice outcomes, partial completion, verification failure and recovery actions. A transport timeout is an unknown outcome to reconcile, not permission to blindly resend.

### 7. Reconcile after posting

Use the same verified event ledger for all controls, supplemented by complete Tally reads and verified opening balances. Reconcile:

- Bills: opening balance + invoices − settlements/returns = remaining balance, by party and original bill.
- Stock: opening + receipts − issues ± returns/transfers = closing, by canonical item/location/batch.
- Bank: book balance, statement balance and approved reconciling items. Match direction, amount, party/account and reference; amount/date alone are suggestions.
- Cash, fixed assets, accruals and tax control accounts against independent evidence.

Support contra transfers and legitimate bank charges without generating duplicate events from both advice and statement. Record unpresented cheques and deposits in transit with evidence, owner, age and later clearance.

Meridian Coast's **PAY-2605-010**, cheque **TEST-CHQ-000189**, is a valid **AED 189** payment issued on 31 May but absent from the May statement. The workflow must permit an approved outstanding-cheque item. Do not delete the payment, invent a bank line or force it to match another transaction.

### 8. Adjust, report and close

Prepare reviewed accrual, rent and depreciation entries and reconcile stock-count/cash-count evidence. Financial reports must identify their company, period, snapshot time, source, accounting basis and verification state. Opening balances and subledgers must feed the same figures. Classification uses configured ledger groups, not words in ledger names.

One period checklist records machine-verified controls, reviewer evidence and explicit reasons for not-applicable items. CA sign-off locks a versioned evidence and report snapshot. Reopening needs a controlled reason and audit trail. Production close depends on reconciled books and evidence; it must not require typing a hidden set of expected answers.

For this fixture, May is a monthly bookkeeping close and VAT activity workpaper only. The company profile explicitly identifies an incomplete April–June test return scope. Do not claim a May filing is complete from this pack.

## Code gaps and required changes

Paths below are relative to this repository. Locations refer to the reviewed working tree and can move during implementation.

| Priority | Observed gap and evidence | Required completion |
|---|---|---|
| Critical | Active checklist routes have no authenticated-user dependency; update looks up only item ID and accepts caller-supplied `completed_by`. `backend/app/api/v1/checklist.py:92,160,202`; no global authentication in `api/v1/__init__.py` or `main.py`. | Authenticate every nonpublic route; enforce tenant/client/period ownership and role on read/write/reset; derive actor server-side; preserve evidence history. Add cross-tenant denial tests. |
| Critical | Chat is unauthenticated, accepts arbitrary message roles and invokes a paid model. Connector-status HTTP endpoint is also unauthenticated. `api/v1/chat.py:35`; `api/v1/tally_ws.py:125`. The websocket itself does validate connector credentials. | Protect HTTP endpoints; constrain roles, input size and cost/rate limits. Scope company data access. Add route-coverage tests with an explicit public allowlist. |
| High | Frontend middleware exists under `src/lib/middleware.ts`, with no discovered middleware/proxy entry at the application root. App layout has no session guard. | Wire the supported frontend session boundary and test unauthenticated navigation. Backend access checks remain authoritative. |
| High | Global checklist and client-period checklist use different models and APIs. Sidebar/report screens are module-first and do not share one persistent company/period selection. | Consolidate on one period state and workspace; redirect legacy checklist UI/API through the canonical service or retire it with migration. |
| High | Opening journal has ledger totals only, without bill-level openings; separate new inventory importer requires Tally's books-beginning date. `api/v1/opening_balances.py:31`; `services/inventory_opening.py:63`. | Build a durable integrated cutover plan with GL/bills/stock/assets and an explicit inception versus migration policy. Reconcile inventory-to-GL treatment. |
| High | General ledgers are tenant-scoped and generic seeding/creation paths remain, while inventory matching has company identity safeguards. | Give financial master selection and mappings the same company-GUID scope; review ledger group, cost-centre and party settings before posting. Remove guessed creation from transaction posting. |
| High | Payment/receipt approval requires a matched statement line once any active statement exists, without restricting that requirement to the relevant bank/statement period. `api/v1/vouchers.py:1752`. | Separate transaction validity from bank clearance; allow evidenced timing differences; scope bank requirements to account and date. This directly blocks the fixture's legitimate unpresented cheque. |
| High | Bank matching can mark a unique amount/date candidate matched without mandatory party/reference evidence. It includes approved but unverified vouchers. `api/v1/bank_reconciliation.py:105`. | Distinguish suggestions, confirmed matches and verified reconciliation. Require adequate identity evidence or user confirmation; test the same-amount wrong-party exception. |
| High | Bank-created drafts omit `created_by`, but approval rejects vouchers with no maker. Bank matching restricts statement debits/credits to Payment/Receipt and excludes Contra. `bank_reconciliation.py:279,672`; `vouchers.py:268`. | Preserve maker/system attribution and event identity; support account-level bank legs of Contra and other valid voucher types. |
| High | Bank completion and close check statement-line matching/arithmetic, not a complete book-to-statement reconciliation with outstanding items. Period comparison sums overlapping statement closings. `bank_reconciliation.py:602`; `periods.py:272–306`. | Account/date-scoped reconciliation with deduplicated statement coverage, book balance and reviewed outstanding schedule; never sum overlapping closing balances. |
| High | Reports use inconsistent populations. VAT/stock/ageing filter verified postings, while balance sheet and several other reports use approved/synced records. Balance sheet is explicitly approximate and uses name heuristics. `api/v1/reports.py:425,535,546,626`. | One reconciled accounting reporting layer; separate draft previews from posted reports; include openings, returns and close adjustments; no approximate report presented as final. |
| High | Stock calculation starts at zero, groups source names rather than canonical identities and only recognises supplier returns as Credit Note. `services/stock_valuation.py:5–23`. It does not consume the new opening-import jobs. | Integrate verified opening allocations and physical event semantics; handle purchase Debit Notes and canonical item/location/batch identities. Reconcile to Tally stock, not just invoice quantities. |
| High | Tally TB/P&L builders use `SVCOMPANYNAME`; parser assumes `LEDGER/CLOSINGBALANCE` shape/signs. P&L takes absolute values and does not construct the fixture's opening/purchases/closing-stock bridge. `reports.py:36–133`. | Contract-test actual Tally exports for company selection, dates, XML escaping, shape and signs. Treat current parser assumptions as integration risks until verified. Build configured statement classifications and stock presentation. |
| High | Period sign-off closes/locks the month, but VAT editing/approval requires it to remain open. VAT approval always returns a blocker because verified box/control mapping is not implemented. `periods.py:642,695,753–769`. | Separate accounting-close and tax-return state machines. Implement reviewed return mappings and control reconciliation before enabling approval. Keep incomplete return periods visibly unready. |
| High | Close requires all `EXPECTED_FIGURE_KEYS` to be supplied manually; stock comparison omits openings. Closed periods still permit checklist changes other than reopening sign-off. `periods.py:245–346,603`. | Replace expected-answer gating with evidence-based reconciliations; retain expected figures only in UAT. Make signed evidence immutable with controlled reopen/correction. |
| High | General PDF extraction explicitly renders at most four pages, then describes the supplied subset to the model as all pages. `services/ai_extraction_service.py:204–259`. | Record page coverage, process complete documents in bounded batches and reconcile combined results. Block financial readiness for skipped, failed or unprocessed pages instead of silently accepting incomplete extraction. |
| High | Queue iteration uses voucher creation time rather than explicit business dependencies. `services/tally_queue.py:57`. | Represent prerequisite openings, receipts, issues, invoices and settlements in the posting plan; check availability by movement date and resume dependencies before dependants. |
| Medium | Upload extraction uses process-local `BackgroundTasks`, with another worker path. Success of an HTTP upload does not ensure durable completion across restarts. `api/v1/documents.py:111,233,399`; `workers/document_processor.py`. | One durable extraction job lifecycle, deduplication/revision identity, retries and visible failure recovery; both entry paths call the same orchestration. |
| Medium | Chat has no company-aware retrieval or source citations. Extracted records and operational tasks do not form one evidence-backed assistant workflow. `api/v1/chat.py`. | Scope retrieval to permitted company/period records; cite document/page/field evidence; separate suggestions from authorised actions; record model/version and reviewer decisions. |

## Meridian Coast acceptance run

Use an isolated test company and authenticated preparer, separate CA approver and authorised setup administrator. The fixture asks for **Meridian Coast Plumbing Trading LLC - UAT MAY26**. Confirm the actual GUID and configuration instead of assuming the similarly named existing company is the intended test target. No existing live company should be renamed or overwritten automatically.

1. **Setup:** review company profile and master reference evidence, then verify all eight stock items, locations, units, parties, financial ledgers and cost centres. Mappings must survive a new document but never cross company GUIDs.
2. **Cutover:** import the reviewed 1 May opening plan with equal AED 75,840 totals, AED 9,640 inventory and four April bill references. Verify Tally balances and bill/stock details before accepting it as complete.
3. **Inbox:** classify the whole operational pack. Keep evaluator files separate. Route controlled exceptions through review; do not process every PDF as a new financial voucher.
4. **Transactions:** process goods purchases with GRNs, goods sales with delivery notes, service income without inventory, expenses, settlements, returns, journals and bank/cash contra. Use dependencies and movement dates, preserving each source reference.
5. **Posting recovery:** disconnect after a Tally acceptance but before Clearbook receives the response, then resume. Also test double-click, two simultaneous workers, changed company, stale approval and partial linked-note completion. Verify no duplicate financial or stock effect.
6. **Reconciliation:** settle opening and current bills correctly; reconcile stock by location and cash evidence; retain the AED 189 outstanding cheque as a timing difference.
7. **Close:** verify independent source-driven totals, complete evidence controls, have the separate CA sign off and confirm locks. Produce a May VAT workpaper without claiming a completed quarter filing.

### Expected financial checks — targets, not observed results

These are supplied fixture comparison targets, not assertions that the current application or Tally already produces them. Compute actuals independently before comparison.

| Check | AED |
|---|---:|
| Statement bank closing | 45,218.20 |
| Book bank closing | 45,029.20 |
| Unpresented cheque: statement minus books | 189.00 |
| Closing cash | 1,937.50 |
| Receivables | 1,409.25 |
| Payables | 1,024.50 |
| Closing inventory | 17,436.00 |
| Net revenue | 10,095.00 |
| Cost of goods sold | 5,970.00 |
| Expenses | 3,580.00 |
| Profit | 545.00 |
| May input VAT movement | 802.30 |
| May output VAT movement | 504.75 |
| May net VAT recoverable movement | 297.55 |
| Closing net VAT control asset, after opening net payable of 100 | 197.55 |
| Total assets and total liabilities/equity, each | 71,709.50 |

Stock presentation check: **9,640 opening + 13,820 goods purchases − 54 purchase returns − 17,436 closing = 5,970 cost of goods sold**. Do not add a second COGS or stock journal merely to force a report to the target.

### Controlled exceptions

| Scenario | Required behaviour |
|---|---|
| Duplicate invoice | Link/quarantine duplicate evidence; one financial event only. |
| Duplicate bank statement | No duplicate statement movements or new payment/receipt drafts. |
| Out-of-period document | Retain its true date; flag for the correct period or reviewed cutover treatment. |
| Excess delivery quantity | Explain the specific excess and block the affected posting plan. |
| Same invoice number, different supplier | Do not classify as duplicate solely by invoice number; resolve party identity. |
| Wrong-party payment with the same amount/date | Do not auto-match to the other party; require correct evidence. |
| Genuine missing master | Confirm complete discovery first; offer reviewed create-and-verify setup. |
| Empty or failed inventory export | Show connection/export state; never infer that all document items are missing. |
| Retry after an uncertain external result | Read back and resume; never blindly create again. |

## Implementation order and release gates

Deliver vertical slices with explicit acceptance evidence, rather than another broad inventory-only release.

1. **Access and workspace boundary:** close public business-route gaps, enforce cross-tenant ownership and authenticated actors, wire frontend session handling, and standardise selected company/period context. Gate: negative access tests for every business route and positive role tests.
2. **Company setup and cutover:** complete reviewed accounting masters and one recoverable opening/subledger plan. Gate: Meridian opening TB, four opening bills and eight-item location stock reconcile in the isolated Tally company; retry has no additional effect.
3. **Canonical financial events and readiness:** classify evidence, link documents, deduplicate events and share all readiness gates across UI/approval/posting. Gate: goods, services, expenses, returns and all controlled exceptions behave correctly.
4. **Settlement and bank reconciliation:** remove clearance-before-approval circularity, add outstanding items and Contra support, unify bank evidence with existing events. Gate: both bank closings reconcile through the single AED 189 outstanding cheque; wrong-party match remains unresolved.
5. **Common accounting reports and close:** include verified openings and movements, correct return semantics, verify Tally export contracts and replace duplicate checklists/expected-answer gates. Gate: independently computed May targets agree and signed evidence cannot silently change.
6. **Tax workflow and evidence-backed AI:** separate return periods/states, implement reconciled tax mappings, then add permission-scoped retrieval and citations. Gate: incomplete quarter cannot be approved/filed; AI cannot bypass accounting controls.

Every release needs suitable backend tests, frontend build/type checks, migration checks, real Tally contract checks in the isolated company and recorded business acceptance results. Repeat the same scenario after an interruption and in a second company to prove recovery and isolation. Compare deployed frontend/backend release identities and migration head before interpreting screenshots as a test result.

Production release also needs a separate operational check: backup restoration, database migrations/rollback strategy, document access/retention, secret handling, background-job monitoring, alert ownership, audit-log retention and failure recovery. Those deployed controls were not established by this source review. Use decimal amounts and explicit currency rounding throughout accounting calculations; existing float-based reports and matching need rounding-boundary tests. A chat prompt mentioning corporate tax does not constitute an implemented corporate-tax workflow; scope that separately from this monthly bookkeeping and VAT workpaper acceptance run.

## Product outcome

The normal experience should be: **select company and month → upload documents → review one exception list → separate CA approval → verified posting → reconciliation → close**. Clearbook should discover, extract, link, reuse confirmed mappings and prepare reconciliations automatically. Users make accounting judgements once, supported by evidence. A missing or uncertain prerequisite must surface at its owning stage with a clear recovery action, rather than sending the user repeatedly between invoice screens and Tally.
