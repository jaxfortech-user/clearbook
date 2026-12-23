"use client";

import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { localToday, useReportRequest } from "@/lib/use-tally-report";
import { useEffect, useState } from "react";
import { AlertCircle, RefreshCw } from "lucide-react";
import { Topbar } from "@/components/layout/topbar";
import { Button } from "@/components/ui/button";
import finance from "@/components/finance-report.module.css";
import { api, getClients, type Client } from "@/lib/api";
import { fmt } from "@/lib/report-utils";

interface OutstandingCustomer {
  party: string;
  outstanding: number;
  invoice_count: number;
  oldest_invoice_date: string;
  // The API calculates this from the invoice date.
  days_overdue: number;
}

interface OutstandingReport {
  client_id: string;
  as_of_date: string;
  source: string;
  rows: OutstandingCustomer[];
  total_outstanding: number;
}

export default function OutstandingPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [report, setReport] = useState<OutstandingReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<"age" | "amount">("age");
  const [asOf, setAsOf] = useState("");
  const startRequest = useReportRequest();

  useEffect(() => {

    let active = true;
    getClients().then(rows => {
      if (!active) return;
      setClients(rows);
      setAsOf(localToday());
      setClientId(chosenCompany(rows, rows[0]?.id ?? ""));
      if (!rows.length) setError("Add a client before loading outstanding invoices.");
    }).catch(error => {
      if (active) setError(error instanceof Error ? error.message : "Could not load clients.");
    });
    return () => { active = false; };
  }, []);

  function load() {
    if (!clientId || loading || !asOf) return;
    const signal = startRequest();
    setReport(null);
    setLoading(true);
    setError("");
    const query = new URLSearchParams({ client_id: clientId, as_of_date: asOf });
    api.get<OutstandingReport>(`/api/v1/reports/outstanding?${query}`, signal)
      .then(result => {
        if (result?.source !== "tally_live" || result.client_id !== clientId ||
            result.as_of_date !== asOf || !Number.isFinite(result.total_outstanding) ||
            !Array.isArray(result.rows) || result.rows.some(row =>
              typeof row?.party !== "string" || typeof row.oldest_invoice_date !== "string" ||
              !Number.isFinite(row.outstanding) || !Number.isInteger(row.invoice_count) ||
              !Number.isInteger(row.days_overdue))) {
          throw new Error("Tally returned an incomplete outstanding invoices report.");
        }
        if (!signal.aborted) setReport(result);
      })
      .catch(error => {
        if (!signal.aborted) setError(error instanceof Error ? error.message : "Could not load outstanding invoices.");
      })
      .finally(() => { if (!signal.aborted) setLoading(false); });
  }

  const visibleReport = report?.client_id === clientId ? report : null;
  const query = search.trim().toLowerCase();
  const rows = (visibleReport?.rows ?? [])
    .filter(row => row.party.toLowerCase().includes(query))
    .sort((a, b) => sort === "age" ? b.days_overdue - a.days_overdue : b.outstanding - a.outstanding);
  const invoiceCount = visibleReport?.rows.reduce((total, row) => total + row.invoice_count, 0) ?? 0;

  return (
    <div className={finance.page}>
      <Topbar
        title="Outstanding Invoices"
        subtitle="Open customer balances from Tally"
        actions={<Button type="button" disabled={!clientId || loading} onClick={load}>
          <RefreshCw aria-hidden /> Read Tally
        </Button>}
      />
      <main className={finance.workspace}>
        <div className={finance.filters}>
          <div className={`${finance.field} ${finance.companyField}`}>
            <label htmlFor="outstanding-client">Client</label>
            <select id="outstanding-client" value={clientId} disabled={loading} onChange={event => {setReport(null);setClientId(rememberCompany(event.target.value));}}>
              {clients.map(client => <option key={client.id} value={client.id}>{client.name}</option>)}
            </select>
          </div>
          <label className={finance.field}>As of<input disabled={loading} type="date" value={asOf} onChange={e=>{setReport(null);setAsOf(e.target.value);}} /></label>
          {visibleReport && <>
            <div className={finance.field}>
              <label htmlFor="outstanding-search">Search customers</label>
              <input id="outstanding-search" type="search" value={search} onChange={event => setSearch(event.target.value)} />
            </div>
            <div className={`${finance.segments} ${finance.alignEnd}`} role="group" aria-label="Sort customers">
              <button type="button" aria-pressed={sort === "age"} onClick={() => setSort("age")}>Oldest first</button>
              <button type="button" aria-pressed={sort === "amount"} onClick={() => setSort("amount")}>Highest balance</button>
            </div>
          </>}
        </div>

        {loading && <p className={finance.notice} role="status">Reading outstanding invoices from Tally…</p>}
        {error && <p className={finance.error} role="alert"><AlertCircle size={16} aria-hidden /> {error}</p>}

        {visibleReport && !loading && <>
          <div className={finance.metric}>
            <p className={finance.metricLabel}>Total outstanding</p>
            <p className={finance.metricValue}>AED {fmt(visibleReport.total_outstanding)}</p>
            <p className={finance.muted}>{invoiceCount} open {invoiceCount === 1 ? "invoice" : "invoices"} across {visibleReport.rows.length} {visibleReport.rows.length === 1 ? "customer" : "customers"}</p>
          </div>
          <section className={finance.panel} aria-labelledby="outstanding-heading">
            <header className={finance.panelHeader}>
              <h2 id="outstanding-heading" className={finance.panelTitle}>Open receivables</h2>
              <span className={finance.muted}>As of {visibleReport.as_of_date}</span>
            </header>
            <div className="table-scroll" tabIndex={0} role="region" aria-label="Outstanding balances by customer">
              <table className={finance.table}>
                <thead><tr>
                  <th scope="col">Customer</th>
                  <th scope="col">Oldest invoice date</th>
                  <th scope="col" className={finance.numeric} aria-sort={sort === "age" ? "descending" : undefined}>Age of oldest invoice (days)</th>
                  <th scope="col" className={finance.numeric}>Open invoices</th>
                  <th scope="col" className={finance.numeric} aria-sort={sort === "amount" ? "descending" : undefined}>Outstanding (AED)</th>
                </tr></thead>
                <tbody>
                  {rows.map(row => <tr key={row.party}>
                    <td>{row.party}</td>
                    <td>{row.oldest_invoice_date}</td>
                    <td className={finance.numeric}>{row.days_overdue}</td>
                    <td className={finance.numeric}>{row.invoice_count}</td>
                    <td className={finance.numeric}><strong>{fmt(row.outstanding)}</strong></td>
                  </tr>)}
                  {!rows.length && <tr><td colSpan={5} className={finance.empty}>
                    {query ? "No customers match your search." : "No outstanding invoices."}
                  </td></tr>}
                </tbody>
              </table>
            </div>
          </section>
        </>}
      </main>
    </div>
  );
}
