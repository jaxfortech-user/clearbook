# Trading workflow acceptance and bank matching

## Before use

Apply migrations 020–021 in staging after migrations 016–019. Migration 021 deliberately fails if the database already has one voucher matched to multiple statement lines; have a CA resolve those duplicates instead of deleting accounting evidence. Deploy the API and frontend together. New sales and purchase postings require a verified client party master; existing parties must be onboarded and checked before enabling queued posting. Existing approved item invoices without reviewed item-ledger allocations must be revised and reapproved before use.

## Customer and supplier onboarding

Open Customers & Suppliers, select the client, and enter the party's legal Tally ledger name, type, full address, city/emirate, country, TRN if registered, contact details, bill-wise setting and credit period. Use the CSV template for bulk entry. Preview reports invalid rows; imports reject duplicate names and commit all rows together. CSV is the supported file format in this release; convert spreadsheets to UTF-8 CSV first.

A CA admin reviews the record and selects Synchronize & verify. Clearbook reads an existing ledger before updating it and requires explicit confirmation before adopting an existing Tally ledger. A transport failure does not prove that the update failed: inspect the existing master and retry synchronization only after resolving its state. A verified status requires Tally read-back of the group, TRN, bill-wise setting, address and country. Renaming a previously synchronized master requires a separate controlled migration.

## Invoice review

The Invoice, stock & dispatch editor provides Item Invoice, Accounting Invoice and As Voucher. Item lines require item, quantity, rate, unit, amount and financial ledger; cost centre is optional and must agree with the corresponding financial row. The total of stock plus VAT must agree with the invoice header. Save stock and financial changes, submit, then use a separate approver. Saving details returns the voucher to Draft. Approved details are locked.

Add each delivery with a unique note number, date, transport references, destination and consignee. These records describe the invoice's deliveries; they do not create a second stock movement. Native Tally delivery-note number/date lists are emitted; shared voucher-level transport fields describe the first delivery, and all per-delivery details remain in Clearbook and narration. Distinct transport/consignee allocations per delivery are NOT claimed as native Tally inventory allocations. Verify native field persistence in the exact Tally version before client sign-off.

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
