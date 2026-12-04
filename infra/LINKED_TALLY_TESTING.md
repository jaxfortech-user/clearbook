# Linked stock notes - Meridian Coast May acceptance

## Release status

The adapter, durable recovery and UI are implemented. Native Tally acceptance is **not run** until this release is deployed and the scenarios below are executed against the dedicated company. Do not equate passing local simulations with live acceptance. VAT 201 completion and native bank clearance remain separate gates.

Apply migration `023_linked_tally_stock_notes` with the matching backend/frontend. Public readiness must report that revision. This release does not migrate already-posted invoices to linked notes or automatically touch any existing Tally records.

## Prepare the test company

1. Use `Meridian Coast Plumbing Trading LLC - UAT MAY26` for the automated run. Keep manual/reference examples in a separate company.
2. Use a Tally licence permitting the source dates; do not substitute month-end dates for 6, 12 and 19 May.
3. Enable tracking numbers for Delivery/Receipt Notes. Create `Main Warehouse` and `Secondary Store`, the eight stock items with the supplied units, and the opening stock/bill balances. Use `Primary Batch` for this pack.
4. Complete the three party-master onboarding routes and synchronize/read back each party before invoice posting. Use a separate preparer and CA approver.
5. Keep other people from changing stock in Tally during each posting sequence. Clearbook serializes its own postings; it cannot lock out someone working in Tally directly.

## First purchase test

- Supplier invoice: `OP-2605-101`, dated 9 May, AED 5,460 gross.
- `GRN-2605-001`, 4 May: 300 metres PVC25, 150 ELB25, 100 TEE25 into Main Warehouse.
- `GRN-2605-003`, 9 May: 200 metres PVC25, 150 ELB25, 100 TEE25 into Secondary Store.
- In the purchase invoice editor choose Item Invoice and Separate linked Tally stock notes. Enter both receipts with all transport/consignee fields from their PDFs. Allocate each quantity to its invoice line, location and batch. Save.
- Select Check Tally & review saved plan. Resolve any missing tracking, godown, unit or connection before proceeding. This check is read-only.
- Submit, approve using the separate account, then post once.
- Expect two Receipt Notes and one Purchase invoice, with different note identities and matching tracking numbers on the invoice. Stock increases by 500 metres/300 elbows/200 tees in total, split between the two locations. The invoice adds no second physical movement.

## Three-delivery test

- Sales invoice: `MC-SI-2605-001`, dated 19 May, AED 1,585.50 gross.
- `DN-2605-001A`, 6 May: 40 metres PVC25 and 20 ELB25.
- `DN-2605-001B`, 12 May: 35 metres PVC25 and 20 ELB25.
- `DN-2605-001C`, 19 May: 25 metres PVC25 and 20 ELB25.
- All three leave Main Warehouse, Primary Batch. Copy the distinct vehicles and consignee sites exactly from each PDF; do not copy the first header to every delivery.
- Complete the same saved-plan check and maker/checker sequence. Expect three Delivery Notes followed by one financial Sales invoice. Stock falls by exactly 100 metres and 60 elbows; invoice posting causes no additional change.
- Inspect each native note's date, external source reference, dispatch document, mode, carrier, B/L number/date, vehicle and consignee name/address/state/country. Tally can assign its own voucher number; the paper number is retained as the native reference and recorded with the returned Tally identity.

## Recovery and negative cases

1. Retry a completed linked posting using recovery. Expect the same note/invoice identities and no new stock movement.
2. In a test connector, interrupt after the second note is accepted but before its response returns. Expect incomplete/verification-required status. Recover the same invoice: read the existing two notes, create only the third and the invoice.
3. Interrupt after the invoice is accepted. Recovery must find that invoice and perform read-back, not create another invoice.
4. If the prior write is absent after an ambiguous timeout, wait five minutes. An authoritative export is required before the missing step can be created. An incomplete/failed export never proves absence.
5. Try reserving the same active note number on another invoice. Expect refusal before any second stock movement. An existing manual Tally note with that source number also blocks creation.
6. Change a native carrier, tracking reference or quantity. Expect verification failure and no blind overwrite. Restore/reconcile the source-approved data before recovery.
7. Confirm a configuration that moves stock on both note and invoice does not receive a verified status. Review/cancel the incorrect records; do not force a pass.
8. Attempt to delete a partially posted invoice. Expect refusal. To abandon it, cancel every created note and invoice manually in Tally, then request cancellation verification in Clearbook. A replacement is available only after those checks succeed.

The progress panel records prepared/sending/verified/review-required steps and errors. An explicit Tally rejection, an offline connection, and a lost write response have different outcomes. Never upload the same payment/advice or statement again to work around a posting error.

## Stock returns and the rest of May

Customer credits with item lines move stock in; supplier-side Debit Notes with item lines move stock out. The accompanying return PDFs are physical evidence, not additional financial vouchers. Check the customer return of two MIX01 units and supplier return of three BV15 units independently.

Continue with the other May sources and evaluator targets: closing stock AED 17,436; bank book AED 45,029.20; statement AED 45,218.20; cash AED 1,937.50; receivables AED 1,409.25; payables AED 1,024.50; profit AED 545.00. Preserve the AED 189 unpresented cheque difference. The May VAT workpaper does not complete the April-June return.

## Native mapping and evidence

The adapter uses `BATCHALLOCATIONS.LIST/TRACKINGNUMBER`, godown/batch and actual/billed quantities for both sides of a tracked movement. Child notes carry their own native transport fields; financial invoices carry the delivery/receipt reference list and approved financial entries. This is not narration-only storage.

Mapping references consulted:

- [Tally delivery-note tracking workflow](https://help.tallysolutions.com/docs/te9rel52/Voucher_Entry/Inventory_Vouchers/Delivery_Note_Voucher.htm)
- [Tally XML integration guidance](https://help.tallysolutions.com/sample-xml/)
- [Developer-maintained native XML tag template](https://github.com/ShwetaSoftwares/excel-to-tally-templates/blob/master/Vouchers-V12-Sales-Purchase-With-Stockitems-Advanced-xml-tags.xml) for batch tracking, reference lists, consignee and dispatch tags.
- [CData's Tally voucher schema](https://cdn.cdata.com/help/HTK/xls/pg_table-reportvoucherregister.htm) for native carrier, bill-of-lading and vehicle fields.

Keep the native XML export, screenshots, Clearbook/Tally identities, stock before/after evidence, actual result, reviewer and date. Field persistence in the client's actual Tally version must pass live read-back. If a version uses a different field, keep the record unverified and calibrate against its exported reference fixture instead of weakening the check.
