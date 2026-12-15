"use client";

import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { Button } from "@/components/ui/button";
import finance from "@/components/finance-report.module.css";
import { api, getClients, type Client } from "@/lib/api";
import { AlertCircle, RefreshCw } from "lucide-react";

function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

interface AgeingRow {
  party: string;
  outstanding: number;
  bucket: string;
  days: number;
  oldest_invoice_date: string;
}

interface AgeingLedger {
  rows: AgeingRow[];
  totals: Record<string, number>;
  grand_total: number;
}

interface AgeingReport {
  client_id: string;
  as_of_date: string;
  source: string;
  ar: AgeingLedger;
  ap: AgeingLedger;
}

const BUCKETS = ["0-30", "31-60", "61-90", "90+"];
function AgeingTable({ title, data, collapsed }: { title: string; data: AgeingLedger; collapsed: boolean }) {
  const rows = (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={`${title} invoice details`}>
      <table className={`${finance.table} ${finance.ageingTable}`}>
        <thead><tr>
          <th scope="col">Party</th>
          <th scope="col">Oldest invoice</th>
          <th scope="col">Age bucket</th>
          <th scope="col" className={finance.numeric}>Days</th>
          <th scope="col" className={finance.numeric}>Outstanding (AED)</th>
        </tr></thead>
        <tbody>
          {data.rows.map((row, index) => (
            <tr key={index}>
              <td>{row.party}</td>
              <td>{row.oldest_invoice_date}</td>
              <td><span className={finance.bucket} data-oldest={row.bucket === "90+"}>{row.bucket}</span></td>
              <td className={finance.numeric}>{row.days}</td>
              <td className={finance.numeric}><strong>{fmt(row.outstanding)}</strong></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );

  return (
    <section className={finance.panel} aria-label={title}>
      <header className={finance.panelHeader}>
        <h2 className={finance.panelTitle}>{title}</h2>
        <div className={finance.ageingTotal}><span>Outstanding</span><strong>AED {fmt(data.grand_total)}</strong></div>
      </header>
      <dl className={finance.ageingBuckets}>
        {BUCKETS.map(bucket => (
          <div key={bucket} data-oldest={bucket === "90+" && !!data.totals[bucket]}>
            <dt>{bucket} days</dt>
            <dd>{data.totals[bucket] ? `AED ${fmt(data.totals[bucket])}` : "—"}</dd>
          </div>
        ))}
      </dl>
      {!data.rows.length ? <p className={finance.emptyAgeing}>No outstanding balances</p>
        : collapsed ? <details className={finance.disclosure}>
          <summary>Invoice details ({data.rows.length})</summary>
          {rows}
        </details> : rows}
    </section>
  );
}

export default function AgeingPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [asOfDate, setAsOfDate] = useState("");
  const [report, setReport] = useState<AgeingReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [clientsError, setClientsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<"ar" | "ap" | "both">("both");
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    setAsOfDate(new Date().toISOString().slice(0, 10));
    let cancelled = false;
    getClients().then(rows => {
      if (cancelled) return;
      setClients(rows);
      setClientId(rows[0]?.id ?? "");
      if (!rows.length) setClientsError("Add a client before generating the ageing report.");
    }).catch(error => {
      if (!cancelled) setClientsError(error instanceof Error ? error.message : "Could not load clients.");
    });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    setReport(null);
    setError(null);
    if (!clientId || !asOfDate) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    const query = new URLSearchParams({ client_id: clientId, as_of_date: asOfDate });
    void api.get<AgeingReport>(`/api/v1/reports/ageing?${query}`).then(result => {
      if (cancelled) return;
      if (result.source !== "tally_live") throw new Error("The ageing report could not confirm a live Tally source.");
      setReport(result);
    }).catch(error => {
      if (!cancelled) setError(error instanceof Error ? error.message : "Could not load the ageing report.");
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; };
  }, [clientId, asOfDate, refreshKey]);

  return (
    <div className={finance.page}>
      <Topbar
        title="AR/AP Ageing"
        subtitle="Outstanding Tally bills by age"
        actions={
          <Button type="button" onClick={() => setRefreshKey(key => key + 1)} disabled={loading || !clientId || !asOfDate}>
            <RefreshCw aria-hidden /> Refresh
          </Button>
        }
      />

      <main className={finance.workspace}>
        <div className={finance.filters}>
          <div className={`${finance.field} ${finance.companyField}`}>
            <label htmlFor="ageing-client">Client</label>
            <select id="ageing-client" value={clientId} onChange={event => setClientId(event.target.value)}>
              {clients.map(client => <option key={client.id} value={client.id}>{client.name}</option>)}
            </select>
          </div>
          <div className={finance.field}>
            <label htmlFor="ageing-as-of">As of date</label>
            <input id="ageing-as-of" type="date" value={asOfDate} onChange={event => setAsOfDate(event.target.value)} />
          </div>
          <div className={`${finance.segments} ${finance.alignEnd}`} role="group" aria-label="Ageing view">
            {([["both", "Both"], ["ar", "Receivables"], ["ap", "Payables"]] as const).map(([option, label]) => (
              <button key={option} type="button" aria-pressed={view === option} onClick={() => setView(option)}>{label}</button>
            ))}
          </div>
        </div>

        {loading && <p className={finance.notice} role="status">Reading outstanding bills from Tally…</p>}

        {(clientsError || (!loading && error)) && (
          <p className={finance.error} role="alert"><AlertCircle size={16} aria-hidden /> {clientsError || error}</p>
        )}

        {!loading && report?.client_id === clientId && report.as_of_date === asOfDate && (
          <>
            {(view === "ar" || view === "both") && <AgeingTable title="Accounts receivable" data={report.ar} collapsed={view === "both"} />}
            {(view === "ap" || view === "both") && <AgeingTable title="Accounts payable" data={report.ap} collapsed={view === "both"} />}
          </>
        )}
      </main>
    </div>
  );
}
