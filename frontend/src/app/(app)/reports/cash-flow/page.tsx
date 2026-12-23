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

interface CFRow { date: string; ref: string; description: string; amount: number; }
interface CFSection { inflows: CFRow[]; outflows: CFRow[]; total_inflows: number; total_outflows: number; net: number; }
interface CashFlowReport { from_date: string; to_date: string; operating: CFSection; investing: CFSection; financing: CFSection; net_change: number; note: string; }

function CashFlowChart({ report }: { report: CashFlowReport }) {
  const activities = [
    { label: "Operating activities", section: report.operating },
    { label: "Investing activities", section: report.investing },
    { label: "Financing activities", section: report.financing },
  ];
  const maxMovement = Math.max(
    ...activities.flatMap(({ section }) => [section.total_inflows, section.total_outflows]),
    1,
  );
  const bars = [
    { label: "Inflow", amount: (section: CFSection) => section.total_inflows, color: COLORS.green },
    { label: "Outflow", amount: (section: CFSection) => section.total_outflows, color: COLORS.red },
  ];

  return (
    <section aria-label="Cash flow by activity" className={finance.panel}>
      <div className={finance.panelHeader}>
        <div>
          <h2 className={finance.panelTitle}>Cash flow by activity</h2>
          <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 3 }}>Inflows and outflows for the selected period</div>
        </div>
        <div style={{ fontSize: 11, color: COLORS.muted }}>Shared scale · AED</div>
      </div>
      <div style={{ padding: "4px 20px 8px" }}>
        {activities.map(({ label, section }) => (
          <div key={label} className="cash-flow-chart-row" style={{ display: "grid", gridTemplateColumns: "minmax(130px, 0.8fr) minmax(220px, 2fr) minmax(110px, 0.7fr)", gap: 18, alignItems: "center", padding: "15px 0", borderBottom: `1px solid ${COLORS.subtle}` }}>
            <div style={{ fontSize: 12.5, fontWeight: 600, color: COLORS.text }}>{label}</div>
            <div className="cash-flow-chart-bars" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {bars.map(({ label: barLabel, amount, color }) => {
                const value = amount(section);
                return (
                  <div key={barLabel} style={{ display: "grid", gridTemplateColumns: "48px minmax(60px, 1fr) 92px", gap: 10, alignItems: "center" }}>
                    <span style={{ fontSize: 10.5, color: COLORS.muted }}>{barLabel}</span>
                    <div role="meter" aria-label={`${label} ${barLabel.toLowerCase()}`} aria-valuemin={0} aria-valuemax={maxMovement} aria-valuenow={value} style={{ height: 8, borderRadius: 5, overflow: "hidden", background: `${color}20` }}>
                      <div style={{ width: `${Math.min(100, (value / maxMovement) * 100)}%`, height: "100%", borderRadius: 5, background: color, transition: "width 0.4s ease" }} />
                    </div>
                    <span style={{ fontSize: 11.5, textAlign: "right", fontWeight: 600, color }}>{fmt(value)}</span>
                  </div>
                );
              })}
            </div>
            <div style={{ textAlign: "right" }}>
              <div style={{ fontSize: 10, color: COLORS.muted, marginBottom: 3 }}>Net activity</div>
              <div style={{ fontSize: 13, fontWeight: 700, color: section.net >= 0 ? COLORS.green : COLORS.red }}>
                {section.net < 0 ? "−" : "+"}{fmt(Math.abs(section.net))}
              </div>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

function CFBlock({ title, section, inColor, outColor }: { title: string; section: CFSection; inColor: string; outColor: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={finance.panel}>
      <button type="button" className={`${finance.panelHeader} ${finance.toggleHeader}`} aria-expanded={open} onClick={() => setOpen(o => !o)}>
        <span className={finance.panelTitle}>{title}</span>
        <span style={{ flexWrap: "wrap", display: "flex", gap: 14, alignItems: "center" }}>
          <span style={{ fontSize: 13, color: inColor }}>+{fmt(section.total_inflows)}</span>
          <span style={{ fontSize: 13, color: outColor }}>−{fmt(section.total_outflows)}</span>
          <span style={{ fontSize: 14, fontWeight: 700, color: section.net >= 0 ? COLORS.green : COLORS.red }}>Net: {fmt(section.net)}</span>
          <span style={{ fontSize: 11, color: COLORS.muted }}>{open ? "▲" : "▼"}</span>
        </span>
      </button>
      {open && (
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className={finance.table}>
          <tbody>
            {section.inflows.map((r, i) => (
              <tr key={`in-${i}`} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}>
                <td style={{ padding: "8px 20px", fontSize: 12, color: COLORS.muted, width: 100 }}>{r.date}</td>
                <td style={{ padding: "8px 16px", fontSize: 13, color: COLORS.text }}>{r.description}</td>
                <td style={{ padding: "8px 20px", textAlign: "right" as const, fontSize: 13, color: inColor, fontWeight: 500 }}>+{fmt(r.amount)}</td>
              </tr>
            ))}
            {section.outflows.map((r, i) => (
              <tr key={`out-${i}`} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}>
                <td style={{ padding: "8px 20px", fontSize: 12, color: COLORS.muted }}>{r.date}</td>
                <td style={{ padding: "8px 16px", fontSize: 13, color: COLORS.text }}>{r.description}</td>
                <td style={{ padding: "8px 20px", textAlign: "right" as const, fontSize: 13, color: outColor, fontWeight: 500 }}>−{fmt(r.amount)}</td>
              </tr>
            ))}
            {section.inflows.length + section.outflows.length === 0 && (
              <tr><td colSpan={3} style={{ padding: "20px", textAlign: "center" as const, color: COLORS.muted, fontSize: 13 }}>No activity</td></tr>
            )}
            <tr style={{ background: COLORS.subtle, borderTop: `2px solid ${COLORS.border}` }}>
              <td colSpan={2} style={{ padding: "10px 20px", fontWeight: 700, fontSize: 13 }}>Net {title}</td>
              <td style={{ padding: "10px 20px", textAlign: "right" as const, fontWeight: 700, fontSize: 14, color: section.net >= 0 ? COLORS.green : COLORS.red }}>{fmt(section.net)}</td>
            </tr>
          </tbody>
        </table></div>
      )}
    </div>
  );
}

export default function CashFlowPage() {
  const startRequest = useReportRequest();
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<CashFlowReport | null>(null);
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

  const load = async () => {
    if (!clientId) return;
    if (loading || !fromDate || !toDate || fromDate > toDate) return;
    const signal = startRequest();
    setReport(null);
    setLoading(true); setError(null);
    try { setReport(await api.get(`/api/v1/reports/cash-flow?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`, signal)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };



  return (
    <div className={finance.page}>
      <Topbar title="Cash Flow Statement" subtitle="Live Tally data · Operating · Investing · Financing"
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
        </div>

        {report && (
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            {[
              { label: "Operating Cash Flow", value: report.operating.net, },
              { label: "Investing Cash Flow", value: report.investing.net, },
              { label: "Financing Cash Flow", value: report.financing.net, },
              { label: "Net Change in Cash", value: report.net_change, big: true },
            ].map(({ label, value, big }) => (
              <div key={label} style={{ flex: 1, padding: "18px 20px", background: big ? (value >= 0 ? "#f0fdf4" : "#fef2f2") : COLORS.card, border: `1px solid ${big ? (value >= 0 ? "#bbf7d0" : "#fecaca") : COLORS.border}`, borderTop: "var(--metric-edge)", borderRadius: 12 } as React.CSSProperties}>
                <div className={finance.metricLabel}>{label}</div>
                <div style={{ fontSize: big ? 24 : 20, fontWeight: 700, color: value >= 0 ? COLORS.green : COLORS.red }}>{value >= 0 ? "+" : "−"}AED {fmt(Math.abs(value))}</div>
              </div>
            ))}
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Loading cash flow…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && (<>
          <CashFlowChart report={report} />
          <CFBlock title="Operating Activities" section={report.operating} inColor={COLORS.green} outColor={COLORS.red} />
          <CFBlock title="Investing Activities" section={report.investing} inColor={COLORS.green} outColor={COLORS.red} />
          <CFBlock title="Financing Activities" section={report.financing} inColor={COLORS.green} outColor={COLORS.red} />
          {report.note && <div style={{ padding: "10px 16px", background: "#fef9ec", border: "1px solid #fde68a", borderRadius: 8, fontSize: 12, color: COLORS.amber }}>{report.note}</div>}
        </>)}
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }
        @media (max-width: 700px) {
          .cash-flow-chart-row { grid-template-columns: minmax(0, 1fr) auto !important; gap: 10px 12px !important; }
          .cash-flow-chart-bars { grid-column: 1 / -1; grid-row: 2; }
        }
      `}</style>
    </div>
  );
}
