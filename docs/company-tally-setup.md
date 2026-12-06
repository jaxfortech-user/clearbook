# Company Tally setup

The shared setup panel is available on Clients > company > Tally and in Tally Settings.
It automatically discovers a saved company's identity and inventory on first use or
when its snapshot is older than five minutes. Saving changed settings triggers discovery.
A snapshot records discovery, not a promise that every transaction is ready.

## Operating flow

1. Save the client's connector and exact Tally company name.
2. Review the discovered company, stock items, units, groups, godowns and warnings.
3. Upload invoices/supporting delivery or goods-receipt notes. Pending item invoices
   contribute to the company's consolidated requirements.
4. Confirm equivalent existing items once. Mappings are scoped to company GUID.
   Uncertain suggestions require confirmation; incompatible unit conversions are blocked.
5. Prepare missing items from the documents or upload the CSV template.
   Review unit precision, group and batch settings, then approve the complete list.
6. The operation persists its approved payload and each creation phase before sending
   XML. Units precede items. Read-back checks name, unit, precision and group/batch settings.
   Interrupted operations are resumed from the saved history; existing masters are read
   before any further creation. Company advisory locking prevents competing Clearbook writes.
7. Use the integrated company opening/migration plan for financial balances, outstanding
   bills and stock. Attach the source statements, review all totals and dates, then have a
   CA admin approve the operation, including the preparing CA. The target must be empty. An explicitly reviewed
   plan may align its books-beginning and financial-year dates; historical transactions are
   never overwritten. The old independent opening imports reject new requests.
8. Review all voucher readiness issues together. Dated delivery availability is reconstructed
   by item/godown/batch and checked against Tally closing stock. Incomplete exports block posting.
   Purchase receipts may introduce a reviewed new batch; non-batch items use Tally's internal
   Primary Batch value in XML without requiring a user-entered batch.
9. Use the normal approval/posting flow. Posting does not create inventory masters.
   Existing linked posting claims, remote identities, read-back and recovery remain in use.

## Recovery and boundaries

- Connection save and tests display failure accurately. A successful connection test verifies
  the selected company's GUID, not just an HTTP response.
- A changed GUID blocks matching/posting until an explicit inspected reconnect. Incomplete
  posting operations must be reconciled first. Old GUID mappings are never applied to a new GUID.
- Creation and opening import operation history records partial results and errors.
  Resume checks the current company and exact master state; it does not overwrite conflicts.
- Primary is an explicit built-in Tally root choice, not a stored StockGroup lookup.
- CSV headers for masters: name,unit,parent_group,batchwise,decimal_places.
- CSV headers for openings: name,unit,godown,batch,quantity,value.
  Opening value is the approved total cost value for that allocation.
- Missing source locations remain unresolved until a reviewer selects a valid godown.
  Missing batch names block batch-tracked items only.
- The synchronous extraction worker and API extraction use the same reconciliation service
  for both delivery and goods-receipt notes. Extraction success survives a reconciliation failure.
- Live Tally changes outside Clearbook are not covered by its advisory lock. Verification
  detects conflicting read-back/stock continuity and stops further posting.

## Release

Both backend and frontend must be released together. Deploy the backend first.
Migration 025_company_tally_setup adds clients.tally_setup and tally_setup_jobs.
Migration 026_accounting_workflow adds reviewed bank/VAT/close evidence and per-account
bank-match uniqueness. See accounting-workflow-implementation.md for release gates.
The existing backend deployment script runs migrations and checks the release/schema.
Do not downgrade away the operation history after a partially completed setup.

Checks: backend unittest suite, frontend production build, Alembic single head and offline SQL.
A read-only live check was performed against Meridian Coast: company identity, catalog,
Primary root and books-beginning date read successfully; missing-item readiness was reported.
No live opening master alteration or voucher posting was performed by this implementation task.
Before releasing writes broadly, exercise approved master creation, opening import and an
interrupted posting/recovery in an isolated Tally test company using representative documents.
