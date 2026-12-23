"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { localToday, useReportRequest } from "@/lib/use-tally-report";

import { usePathname, useRouter } from "next/navigation";

import { Fragment, useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import finance from "@/components/finance-report.module.css";
import {
  getClients, getTrialBalance, getPLReport,
  type Client, type TrialBalanceReport, type PLReport,
} from "@/lib/api";
import { AlertCircle, TrendingUp, ChevronDown, RefreshCw } from "lucide-react";

type ReportType = "trial_balance" | "profit_loss";

function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function AmountCell({ value, dim }: { value: number | null | undefined; dim?: boolean }) {
  const unavailable = value == null;
  return (
    <td title={unavailable ? "This movement was not returned by the current Tally report." : undefined} style={{ padding: "9px 16px", textAlign: "right", fontSize: "13px", color: unavailable || value === 0 ? "#c0c0c0" : dim ? "#525252" : "#192952" }}>
      {unavailable ? "N/A" : value === 0 ? "—" : fmt(value)}
    </td>
  );
}

function TrialBalanceView({ report }: { report: TrialBalanceReport }) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>(
    Object.fromEntries(report.groups.map(g => [g.name, true]))
  );
  return (
    <div className={finance.panel}>
      <div className={finance.panelHeader}>
        <div>
          <h2 className={finance.panelTitle}>Trial balance</h2>
          <span style={{ marginLeft: "10px", fontSize: "12px", color: "#5a6b89" }}>{report.period}</span>
        </div>
        <span style={{ fontSize: "12px", color: "#059669", fontWeight: 600 }}>Live from Tally · AED</span>
      </div>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className={finance.table}>
        <thead>
          <tr style={{ borderBottom: "1px solid #e3e8f2", background: "#f3f5fa" }}>
            <th scope="col" style={{ textAlign: "left" }}>Ledger</th>
            <th scope="col" style={{ textAlign: "right" }}>Opening Dr</th>
            <th scope="col" style={{ textAlign: "right" }}>Opening Cr</th>
            <th scope="col" style={{ textAlign: "right" }}>Txn Dr</th>
            <th scope="col" style={{ textAlign: "right" }}>Txn Cr</th>
            <th scope="col" style={{ textAlign: "right" }}>Closing Dr</th>
            <th scope="col" style={{ textAlign: "right" }}>Closing Cr</th>
          </tr>
        </thead>
        <tbody>
          {report.groups.map(group => (
            <Fragment key={group.name}>
              <tr className={finance.groupRow}>
                <td colSpan={7}>
                  <button type="button" className={finance.groupToggle} aria-expanded={!!expanded[group.name]} onClick={() => setExpanded(p => ({ ...p, [group.name]: !p[group.name] }))}>
                    <ChevronDown aria-hidden size={13} style={{ transform: expanded[group.name] ? undefined : "rotate(-90deg)" }} />
                    {group.name}
                  </button>
                </td>
              </tr>
              {expanded[group.name] && group.entries.map((entry, i) => (
                <tr key={i} style={{ borderBottom: "1px solid #f5f5f5" }}>
                  <td style={{ padding: "9px 20px 9px 36px", fontSize: "13px", color: "#192952" }}>{entry.ledger}</td>
                  <AmountCell value={entry.opening_dr} dim />
                  <AmountCell value={entry.opening_cr} dim />
                  <AmountCell value={entry.transactions_dr} />
                  <AmountCell value={entry.transactions_cr} />
                  <AmountCell value={entry.closing_dr ?? 0} />
                  <AmountCell value={entry.closing_cr ?? 0} />
                </tr>
              ))}
            </Fragment>
          ))}
          {/* Totals row */}
          <tr style={{ borderTop: "2px solid #e3e8f2", background: "#f3f5fa" }}>
            <td style={{ padding: "11px 20px", fontSize: "12px", fontWeight: 700, color: "#192952" }}>Total</td>
            <td colSpan={4} />
            <td style={{ padding: "11px 16px", textAlign: "right", fontSize: "13px", fontWeight: 700, color: "#1d4ed8" }}>{fmt(report.totals.debit)}</td>
            <td style={{ padding: "11px 16px", textAlign: "right", fontSize: "13px", fontWeight: 700, color: "#16a34a" }}>{fmt(report.totals.credit)}</td>
          </tr>
        </tbody>
      </table></div>
    </div>
  );
}

function PLView({ report }: { report: PLReport }) {
  const profit = report.net_profit >= 0;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      {/* Summary cards */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 220px), 1fr))", gap: "12px" }}>
        {[
          { label: "Total Income", value: report.total_income, color: "#059669", bg: "#f0fdf4" },
          { label: "Total Expenses", value: report.total_expenses, color: "#dc2626", bg: "#fef2f2" },
          { label: profit ? "Net Profit" : "Net Loss", value: Math.abs(report.net_profit), color: profit ? "#059669" : "#dc2626", bg: profit ? "#f0fdf4" : "#fef2f2" },
        ].map(({ label, value, color, bg }) => (
          <div key={label} style={{ padding: "16px 20px", background: bg, border: "1px solid #e3e8f2", borderTop: "var(--metric-edge)", borderRadius: "12px" }}>
            <div style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: "6px" }}>{label}</div>
            <div style={{ fontSize: "22px", fontWeight: 700, color, fontFamily: "monospace" }}>AED {fmt(value)}</div>
          </div>
        ))}
      </div>

      {/* Income + Expense tables side by side */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "12px" }}>
        {/* Income */}
        <div className={finance.panel}>
          <div className={finance.panelHeader}>
            <h2 className={finance.panelTitle}>Income</h2>
          </div>
          <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className={finance.table}>
            <tbody>
              {report.income.map((item, i) => (
                <tr key={i} style={{ borderBottom: i < report.income.length - 1 ? "1px solid #f5f5f5" : "none" }}>
                  <td style={{ padding: "9px 20px", fontSize: "13px", color: "#192952" }}>{item.name}</td>
                  <td style={{ padding: "9px 20px", textAlign: "right", fontSize: "13px", fontWeight: 500, color: "#059669" }}>{fmt(item.amount)}</td>
                </tr>
              ))}
              <tr style={{ borderTop: "2px solid #e3e8f2", background: "#f0fdf4" }}>
                <td style={{ padding: "10px 20px", fontSize: "12px", fontWeight: 700 }}>Total Income</td>
                <td style={{ padding: "10px 20px", textAlign: "right", fontSize: "13px", fontWeight: 700, color: "#059669" }}>{fmt(report.total_income)}</td>
              </tr>
            </tbody>
          </table></div>
        </div>

        {/* Expenses */}
        <div className={finance.panel}>
          <div className={finance.panelHeader}>
            <h2 className={finance.panelTitle}>Expenses</h2>
          </div>
          <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className={finance.table}>
            <tbody>
              {report.expenses.map((item, i) => (
                <tr key={i} style={{ borderBottom: i < report.expenses.length - 1 ? "1px solid #f5f5f5" : "none" }}>
                  <td style={{ padding: "9px 20px", fontSize: "13px", color: "#192952" }}>{item.name}</td>
                  <td style={{ padding: "9px 20px", textAlign: "right", fontSize: "13px", fontWeight: 500, color: "#dc2626" }}>{fmt(item.amount)}</td>
                </tr>
              ))}
              <tr style={{ borderTop: "2px solid #e3e8f2", background: "#fef2f2" }}>
                <td style={{ padding: "10px 20px", fontSize: "12px", fontWeight: 700 }}>Total Expenses</td>
                <td style={{ padding: "10px 20px", textAlign: "right", fontSize: "13px", fontWeight: 700, color: "#dc2626" }}>{fmt(report.total_expenses)}</td>
              </tr>
            </tbody>
          </table></div>
        </div>
      </div>

      {/* Net profit row */}
      <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "16px 24px", background: profit ? "#f0fdf4" : "#fef2f2", border: `1px solid ${profit ? "#bbf7d0" : "#fecaca"}`, borderRadius: "12px", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span style={{ fontSize: "14px", fontWeight: 600, color: profit ? "#059669" : "#dc2626" }}>{profit ? "Net Profit" : "Net Loss"} — {report.period}</span>
        <span style={{ fontSize: "20px", fontWeight: 700, color: profit ? "#059669" : "#dc2626" }}>AED {fmt(Math.abs(report.net_profit))}</span>
      </div>
    </div>
  );
}

export default function ReportsPage() {
  const startRequest = useReportRequest();
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const path = usePathname();
  const router = useRouter();
  const reportType: ReportType = path.endsWith("/trial-balance") ? "trial_balance" : "profit_loss";
  const [report, setReport] = useState<TrialBalanceReport | PLReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const params = new URLSearchParams(window.location.search);
    getClients().then(rows => {
      if (!active) return;
      const today = localToday();
      setFromDate(params.get("from_date") || today.slice(0, 8) + "01");
      setToDate(params.get("to_date") || today);
      setClients(rows);
      setClientId(chosenCompany(rows, rows[0]?.id ?? ""));
      if (!rows.length) setError("Add a client before reading Tally.");
    }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);

  const fetchReport = async () => {
    if (!clientId) return;
    if (loading || !fromDate || !toDate || fromDate > toDate) return;
    const signal = startRequest();
    setReport(null);
    setLoading(true);
    setError(null);
    try {
      if (reportType === "profit_loss") {
        const nextReport = await getPLReport(clientId, fromDate, toDate, signal);
        if (nextReport.source !== "tally_live") throw new Error("Live data unavailable. This report was not confirmed as coming from Tally.");
        setReport(nextReport);
      } else {
        const nextReport = await getTrialBalance(clientId, fromDate, toDate, signal);
        if (nextReport.source !== "tally_live") throw new Error("Live data unavailable. This report was not confirmed as coming from Tally.");
        setReport(nextReport);
      }
    } catch (e: unknown) {
      setReport(null);
      const reason = e instanceof Error ? e.message : "The Tally report could not be loaded.";
      setError(reason.includes("Live data unavailable") ? reason : `Live data unavailable. ${reason}`);
    } finally {
      setLoading(false);
    }
  };




  return (
    <div className={finance.page}>
      <Topbar
        title={reportType === "trial_balance" ? "Trial Balance" : "Profit & Loss"}
        subtitle="Tally-sourced reports"
        actions={
          <button disabled={loading || !clientId || !fromDate || !toDate || fromDate > toDate} onClick={fetchReport} style={{ display: "flex", alignItems: "center", gap: "6px", height: "32px", padding: "0 14px", background: "#2f52c4", color: "#fff", border: "none", borderRadius: "8px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
            onMouseEnter={e => (e.currentTarget.style.background = "#2444a8")}
            onMouseLeave={e => (e.currentTarget.style.background = "#2f52c4")}
          >
            <RefreshCw size={12} /> Read Tally
          </button>
        }
      />

      <div className={finance.workspace}>
        {/* Controls */}
        <div className={finance.filters}>
          <div className={`${finance.field} ${finance.companyField}`}>
            <label htmlFor="finance-client">Client</label>
            <select id="finance-client" value={clientId} disabled={loading} onChange={e => {setReport(null); setClientId(rememberCompany(e.target.value));}}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            <label>From<input type="date" value={fromDate} disabled={loading} onChange={e => {setReport(null); setFromDate(e.target.value);}} /></label>
          </div>
          <div className={finance.field}>
            <label>To<input type="date" value={toDate} disabled={loading} onChange={e => {setReport(null); setToDate(e.target.value);}} /></label>
          </div>
          <div className={finance.field}>
            <label htmlFor="finance-report-type">Report Type</label>
            <select id="finance-report-type" value={reportType} onChange={e => router.push(e.target.value === "trial_balance" ? "/reports/trial-balance" : "/reports/profit-loss")}>
              <option value="profit_loss">Profit & Loss</option>
              <option value="trial_balance">Trial Balance</option>
            </select>
          </div>
        </div>

        {loading && (
          <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", justifyContent: "center", padding: "60px 0", gap: "10px" }}>
            <div style={{ width: "18px", height: "18px", border: "2px solid #e3e8f2", borderTopColor: "#2f52c4", borderRadius: "50%", animation: "spin 0.7s linear infinite" }} />
            <span style={{ fontSize: "13px", color: "#5a6b89" }}>Fetching from Tally…</span>
          </div>
        )}

        {!loading && error && (
          <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{error}</span>
          </div>
        )}

        {!loading && !error && !report && (
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "10px", padding: "60px 20px" }}>
            <TrendingUp size={28} color="#d4d4d4" />
            <p style={{ fontSize: "13px", color: "#5a6b89", margin: 0 }}>Select a client and report type to view</p>
          </div>
        )}

        {!loading && report && (
          report.report_type === "profit_loss"
            ? <PLView report={report as PLReport} />
            : <TrialBalanceView report={report as TrialBalanceReport} />
        )}
      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
