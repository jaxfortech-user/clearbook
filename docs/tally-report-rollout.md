# Tally report rollout

The API serializes report reads per connector in one backend process. The
Windows connector serializes local requests. Keep one owner for each connector
WebSocket and one connector per Tally endpoint. The backend lock and cooldown
are in memory and do not coordinate separate workers.

## Before rollout

1. Check for outstanding postings. Reconcile uncertain writes against Tally
   before retrying them. A report timeout alone requires no voucher resubmission.
2. Test on a separate connector with a verified test company, no queued jobs,
   and a known set of reports for the same dates. Use the backend and Windows
   connector built from the same revision. The workflows are **Deploy Backend**
   and **Build ClearbookConnector.exe**. A backend deployment alone leaves
   the old polling behavior on Windows.
3. Check that Tally responds locally before connecting. Start the updated
   connector and wait for the correct company to appear online.

## Read-only acceptance checks

Run one report at a time. Check the Tally window between reads. Stop on a
timeout, missing values, or an unresponsive window.

- Compare a one-month sales and purchase register with the dashboard, then
  compare cash flow, expenses, open bills, ageing and one party ledger with
  Tally for the same dates.
- Compare native Profit and Loss and Balance Sheet totals. Verify Trial Balance
  debits and credits separately using a company with more than 16 ledgers
  and nonzero opening inventory. Verify the first day of books as well.
- Compare stock summary opening and closing quantities, valuation, inventory
  analysis, stock movements and dashboard closing figures. Include an item
  with no activity during the selected period.
- Compare bank and VAT controls with their ledger movements. Check the
  reconciliation reports with known differences. Do not approve a return,
  post vouchers or close a period as part of these tests.
- Try a second report on the same PC while the first is running. Expect a
  busy response. Simulate a timeout only with a test double.

## Recovery

Search backend logs for `Tally report paused` and note the PC, stage, time
and reason. The backend pauses report reads for two minutes after a stalled
export. After a local timeout the updated connector continues sending status
without probing Tally for two minutes. A pending local connection can extend
that interval. Timing out cannot cancel work already inside Tally.

If Tally stays frozen, stop the connector and follow the site's Tally recovery
procedure. Check the company and pending postings before reconnecting. If a
report fails acceptance, stop rollout and retain the failed stage and version
for diagnosis. Do not retry with a full unfiltered balance export.
