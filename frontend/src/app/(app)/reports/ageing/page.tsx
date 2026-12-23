"use client";
import { rememberCompany } from "@/lib/company-selection";
import { usePathname, useRouter } from "next/navigation";


import { useTallyReport, type TallyReportSource } from "@/lib/use-tally-report";
import { Topbar } from "@/components/layout/topbar";
import { Button } from "@/components/ui/button";
import finance from "@/components/finance-report.module.css";
import { AlertCircle, RefreshCw } from "lucide-react";

function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

interface AgeingRow {
  party: string;
  invoice_reference: string;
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

interface AgeingReport extends TallyReportSource {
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
          <th scope="col">Reference</th><th scope="col">Bill date</th>
          <th scope="col">Age bucket</th>
          <th scope="col" className={finance.numeric}>Days</th>
          <th scope="col" className={finance.numeric}>Outstanding (AED)</th>
        </tr></thead>
        <tbody>
          {data.rows.map((row, index) => (
            <tr key={index}>
              <td>{row.party}</td>
              <td>{row.invoice_reference}</td><td>{row.oldest_invoice_date}</td>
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
  const path = usePathname();
  const router = useRouter();
  const view = path.endsWith("/receivables-ageing") ? "ar" : path.endsWith("/payables-ageing") ? "ap" : "both";
  const { clients, clientId, asOfDate, report, loading, error, load, setClientId, setAsOfDate } =
    useTallyReport<AgeingReport>("ageing");

  return (
    <div className={finance.page}>
      <Topbar
        title={view === "ar" ? "Receivables Ageing" : view === "ap" ? "Payables Ageing" : "AR/AP Ageing"}
        subtitle="Outstanding Tally bills by age"
        actions={
          <Button type="button" onClick={load} disabled={loading || !clientId || !asOfDate}>
            <RefreshCw aria-hidden /> {loading ? "Reading..." : "Read Tally"}
          </Button>
        }
      />

      <main className={finance.workspace}>
        <div className={finance.filters}>
          <div className={`${finance.field} ${finance.companyField}`}>
            <label htmlFor="ageing-client">Client</label>
            <select id="ageing-client" disabled={loading} value={clientId} onChange={event => setClientId(rememberCompany(event.target.value))}>
              {clients.map(client => <option key={client.id} value={client.id}>{client.name}</option>)}
            </select>
          </div>
          <div className={finance.field}>
            <label htmlFor="ageing-as-of">As of date</label>
            <input id="ageing-as-of" type="date" disabled={loading} value={asOfDate} onChange={event => setAsOfDate(event.target.value)} />
          </div>
          <div className={`${finance.segments} ${finance.alignEnd}`} role="group" aria-label="Ageing view">
            {([["both", "Both"], ["ar", "Receivables"], ["ap", "Payables"]] as const).map(([option, label]) => (
              <button key={option} type="button" aria-pressed={view === option} onClick={() => router.push("/reports/" + ({both:"ageing",ar:"receivables-ageing",ap:"payables-ageing"})[option])}>{label}</button>
            ))}
          </div>
        </div>

        {!loading && !report && !error && <p className={finance.notice}>Check the client and date, then select Read Tally.</p>}
        {loading && <p className={finance.notice} role="status">Reading outstanding bills from Tally…</p>}

        {(!loading && error) && (
          <p className={finance.error} role="alert"><AlertCircle size={16} aria-hidden /> {error}</p>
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
