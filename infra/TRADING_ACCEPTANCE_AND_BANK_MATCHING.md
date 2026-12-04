# Trading workflow acceptance and bank matching

## Before use

Apply migrations 020–022 in staging after migrations 016–019. Migration 021 deliberately fails if the database already has one voucher matched to multiple statement lines; have a CA resolve those duplicates instead of deleting accounting evidence. Migration 022 adds reviewed document provenance and purchase receipt details; it does not post or change existing Tally records. Deploy the API and frontend together. New sales and purchase postings require a verified client party master; existing parties must be onboarded and checked before enabling queued posting. Existing approved item invoices without reviewed item-ledger allocations must be revised and reapproved before use.

## Customer and supplier onboarding

Open Customers & Suppliers, select the client, and enter the party's legal Tally ledger name, type, full address, city/emirate, country, TRN if registered, contact details, bill-wise setting and credit period. Use the CSV template for bulk entry. Preview reports invalid rows; imports reject duplicate names and commit all rows together. CSV is the supported file format in this release; convert spreadsheets to UTF-8 CSV first.

A CA admin reviews the record and selects Synchronize & verify. Clearbook reads an existing ledger before updating it and requires explicit confirmation before adopting an existing Tally ledger. A transport failure does not prove that the update failed: inspect the existing master and retry synchronization only after resolving its state. A verified status requires Tally read-back of the group, TRN, bill-wise setting, address and country. Renaming a previously synchronized master requires a separate controlled migration.

For an extracted document, first select its reviewed side, then use Customer / supplier master > Review party from this document. Complete missing city, country, address and contact fields; these are not inferred. Confirm the review and create the master, then follow the existing CA-admin synchronization step. An existing name or previously used source document is not overwritten. The source document, extraction fingerprint, extracted draft, corrected fields and reviewer are audited. A changed extraction or document side invalidates the previous review. Creation does not approve a voucher or write to Tally.

## Invoice review

The Invoice, stock & dispatch editor provides Item Invoice, Accounting Invoice and As Voucher. Item lines require item, quantity, rate, unit, amount and financial ledger; cost centre is optional and must agree with the corresponding financial row. The total of stock plus VAT must agree with the invoice header. Save stock and financial changes, submit, then use a separate approver. Saving details returns the voucher to Draft. Approved details are locked.

Sales delivery notes and purchase receipt notes have separate schemas. Both retain note number/date, dispatch document, mode of transport, destination, carrier/agent, bill of lading or LR-RR number/date, vehicle, consignee name/address/state/country and notes. Old purchase delivery-note data can be reviewed as receipt notes without changing the original stored record until saved.

Invoice-reference mode does not create stock movements. It supports dated note references and one shared native transport header, verified on read-back. Conflicting header values and carrier/consignee fields without an established native mapping are rejected before approval, rather than silently using the first delivery or putting consignee information into buyer fields. Notes are still available to edit into linked-note mode.

The selected target workflow is separate linked native Delivery Note or Receipt Note vouchers. The editor can prepare this plan with per-movement invoice-line quantities, godown and batch. Total movement quantities must equal each invoice line exactly; duplicate allocations and stale invoice-line indexes are rejected. Saved plans expose stable distinct child identities and tracking numbers for review. **The native posting adapter is NOT implemented/enabled.** Approval and direct/queued posting block linked-note plans before any Tally write. A review plan is not an inventory transaction and must not be reported as native Tally acceptance.

Before implementing/enabling that adapter, obtain a test-company XML export containing (1) three Delivery Notes for one Sales invoice with distinct dates, vehicles and consignees, and (2) a Receipt Note linked to a Purchase invoice with every receipt field populated. Include the invoice and notes in the same export. Use real godown/batch/tracking configuration for the pilot. Tally's integration guidance calls for creating the required entry and exporting its XML to establish optional field structures: https://help.tallysolutions.com/sample-xml/.

Use that fixture to implement actual/billed stock quantity and tracking links, persisted child posting attempts and read-back verification. Exercise failures after each child write and before/after invoice transmission; retries must reconcile existing child identities before sending another write. Compare stock before/after independently: notes move stock once, and the linked invoice must not move it again. The migration and planning UI alone do not close this acceptance gate.

## Bank matching workflow

1. Upload the statement in Bank Reconciliation, confirm bank account, period, opening balance, closing balance and parsed debit/credit direction against the original file.
2. Review suggestions. A suggestion is not confirmation that Tally's own bank reconciliation was updated. Choose the correct voucher using bank reference, party, account, direction, amount and transaction date.
3. For one bank transaction settling several invoices, prepare one balanced payment/receipt voucher with distinct bill allocations. For several payments settling one invoice, use a separate voucher per actual bank movement. Do not reuse a single voucher against multiple statement lines.
4. If fees were deducted, use financial entries reflecting the actual gross settlement and bank charge, supported by the statement and invoice evidence. Do not force-match a different amount. FX differences, unidentified receipts, chargebacks and timing differences remain unresolved until a CA reviews and posts the supporting adjustment.
5. Approve through a second account, post and read back from Tally. Mark the Clearbook statement line matched only after checking the actual voucher and amount. A voucher can be provisionally matched before posting; completion still requires a verified posting.
6. A CA admin completes the reconciliation after every line is matched to a verified voucher and opening balance plus statement movements equals the closing statement balance. Reopen a completed reconciliation before changing matches; preserve the review notes and audit trail.
7. Clearbook's completed status means its statement matching is complete. Tally-native bank dates, instrument clearance and bank reconciliation must be checked separately in Tally; the API explicitly reports `tally_bank_reconciliation_verified: false`.

## Real Tally acceptance exercise

Use a dedicated TEST company with an approved test client connection and separate preparer/approver accounts. Set the two acceptance tokens as `CLEARBOOK_ACCEPTANCE_MAKER_TOKEN` and `CLEARBOOK_ACCEPTANCE_CHECKER_TOKEN` in the execution environment. Never commit or include tokens in evidence.

Run `backend/scripts/tally_trading_acceptance.py` with `--api`, `--client-id`, `--test-company`, `--posting-date YYYY-MM-DD`, `--confirm-create-test-records` and `--output`. The runner checks the exact saved company name, creates uniquely named test records, follows submit → approve → post → read-back, and stops on the first unverified result. It retains a JSON evidence file with voucher IDs so partial runs can be investigated without blindly recreating entries. It does not delete records. Confirm the test company's allowed dates and licence before running.

The automated scenarios cover both master types, sales accounting/item invoices, purchase accounting/item/As Voucher, cash receipt/payment, and one item sales invoice with three dated deliveries and ten units per delivery. For each scenario, a CA must also inspect the native Tally screen and compare it with the PDF requirement screenshots: entry mode, party/address, stock quantity/rate/unit, ledger and cost-centre allocations, VAT, supplier invoice reference and dispatch details.

Complete these additional evidence cases before acceptance: invalid CSV and duplicate import; simultaneous import; two editors attempting to overwrite changes; missing master; offline connector; response timeout after transmission; duplicate posting; bank receipt and payment against a controlled statement; equal amounts with different parties; split/combined settlements; charges and timing differences; completed reconciliation editing; and independent trial balance/stock/VAT comparison. Record expected result, actual result, source document, Tally voucher identity, reviewer and date. Local tests and XML generation are not live Tally proof.

Live exercise status: **NOT RUN** until the user identifies and authorizes the dedicated test company, the updated migrations/code are deployed, and separate account credentials are available. No acceptance statement should claim these steps passed based on code inspection alone.
