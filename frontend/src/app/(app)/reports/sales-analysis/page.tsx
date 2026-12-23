"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { localToday, useReportRequest } from "@/lib/use-tally-report";
import { api } from "@/lib/api";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import finance from "@/components/finance-report.module.css";
import { getClients, type Client } from "@/lib/api";
import { fmt, COLORS } from "@/lib/report-utils";
import { RefreshCw, AlertCircle } from "lucide-react";

interface SalesReport {
  from_date: string; to_date: string; total_sales: number; invoice_count: number;
  by_month: { month: string; amount: number }[];
  by_customer: { customer: string; amount: number }[];
}

function Bar({ value, max, color }: { value: number; max: number; color: string }) {
  const pct = max > 0 ? (value / max) * 100 : 0;
  return <div style={{ height: 6, background: `${color}20`, borderRadius: 3, overflow: "hidden" }}><div style={{ height: "100%", width: `${pct}%`, background: color, borderRadius: 3, transition: "width 0.4s" }} /></div>;
}

export default function SalesAnalysisPage() {
  const startRequest = useReportRequest();
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<SalesReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<"month" | "customer">("month");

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

  const load = async () => {
    if (!clientId) return;
    if (loading || !fromDate || !toDate || fromDate > toDate) return;
    const signal = startRequest();
    setReport(null);
    setLoading(true); setError(null);
    try { setReport(await api.get(`/api/v1/reports/sales-analysis?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`, signal)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };



  const rows = view === "month" ? report?.by_month ?? [] : report?.by_customer ?? [];
  const maxVal = Math.max(...rows.map(r => r.amount), 1);
  const tab = (active: boolean) => ({ padding: "5px 14px", borderRadius: 6, fontSize: 12.5, fontWeight: 600, cursor: "pointer" as const, border: "none", background: active ? COLORS.primary : "transparent", color: active ? "#fff" : COLORS.text });

  return (
    <div className={finance.page}>
      <Topbar title="Sales Analysis" subtitle="Live Tally data · Net revenue by customer and period (excluding VAT)"
        actions={<button disabled={loading || !clientId || !fromDate || !toDate || fromDate > toDate} onClick={load} className={finance.action}><RefreshCw size={12} /> Read Tally</button>} />
      <div className={finance.workspace}>
        <div className={finance.filters}>
          <div className={`${finance.field} ${finance.companyField}`}>
            <label htmlFor="finance-client">Client</label>
            <select id="finance-client" value={clientId} disabled={loading} onChange={e => {setReport(null); setClientId(rememberCompany(e.target.value));}}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          {[["From", fromDate, setFromDate], ["To", toDate, setToDate]].map(([lbl, val, set]) => (
            <div key={lbl as string} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <label htmlFor={`finance-${lbl}`}>{lbl as string}</label>
              <input id={`finance-${lbl}`} type="date" value={val as string} disabled={loading} onChange={e => {setReport(null); (set as (v: string) => void)(e.target.value);}} />
            </div>
          ))}
          <button disabled={loading || !clientId || !fromDate || !toDate || fromDate > toDate} onClick={load} className={finance.action}>Load</button>
          <div style={{ flexWrap: "wrap", minWidth: 0,  marginLeft: "auto", display: "flex", gap: 4, background: COLORS.subtle, borderRadius: 8, padding: 3 }}>
            <button onClick={() => setView("month")} style={tab(view === "month")}>By Month</button>
            <button onClick={() => setView("customer")} style={tab(view === "customer")}>By Customer</button>
          </div>
        </div>

        {report && (
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            {[
              { label: "Net Revenue", value: report.total_sales, color: COLORS.green },
              { label: "Sales Documents", value: report.invoice_count, color: COLORS.primary, isCount: true },
              { label: "Avg. Net per Document", value: report.invoice_count > 0 ? report.total_sales / report.invoice_count : 0, color: COLORS.amber },
              { label: "Top Customer", value: report.by_customer[0]?.amount ?? 0, label2: report.by_customer[0]?.customer, color: COLORS.primary },
            ].map(({ label, value, color, isCount, label2 }) => (
              <div key={label} className={finance.metric}>
                <div className={finance.metricLabel}>{label}</div>
                <div className={finance.metricValue}>{isCount ? value : `AED ${fmt(value as number)}`}</div>
                {label2 && <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 4, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{label2}</div>}
              </div>
            ))}
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Analysing sales…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && rows.length > 0 && (
          <div className={finance.panel}>
            <div className={finance.panelHeader}>
              <h2 className={finance.panelTitle}>{view === "month" ? "Monthly Net Revenue Trend" : "Top Customers by Net Revenue"}</h2>
            </div>
            <div style={{ padding: "12px 0" }}>
              {rows.map((r, i) => {
                const label = "month" in r ? (r as { month: string }).month : (r as { customer: string }).customer;
                return (
                  <div key={i} className="layout-grid" style={{ padding: "10px 20px", display: "grid", gridTemplateColumns: "180px 1fr 140px", gap: 16, alignItems: "center" }}>
                    <span style={{ fontSize: 13, color: COLORS.text, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{label}</span>
                    <Bar value={r.amount} max={maxVal} color={COLORS.green} />
                    <span style={{ fontSize: 13, fontWeight: 600, textAlign: "right" as const, color: COLORS.green }}>AED {fmt(r.amount)}</span>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
