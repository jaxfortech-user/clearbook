"use client";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch, COLORS } from "@/lib/report-utils";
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
    <section aria-label="Cash flow by activity" style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
      <div style={{ padding: "14px 20px", borderBottom: `1px solid ${COLORS.border}`, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <div>
          <div style={{ fontSize: 13, fontWeight: 700, color: COLORS.text }}>Cash Flow by Activity</div>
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
                    <span style={{ fontSize: 11.5, textAlign: "right", fontFamily: "monospace", fontWeight: 600, color }}>{fmt(value)}</span>
                  </div>
                );
              })}
            </div>
            <div style={{ textAlign: "right" }}>
              <div style={{ fontSize: 10, color: COLORS.muted, marginBottom: 3 }}>Net activity</div>
              <div style={{ fontSize: 13, fontFamily: "monospace", fontWeight: 700, color: section.net >= 0 ? COLORS.green : COLORS.red }}>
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
  const [open, setOpen] = useState(true);
  return (
    <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
      <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "12px 20px", borderBottom: `1px solid ${COLORS.border}`, display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }} onClick={() => setOpen(o => !o)}>
        <span style={{ fontSize: 13, fontWeight: 700 }}>{title}</span>
        <div style={{ flexWrap: "wrap",  display: "flex", gap: 20, alignItems: "center" }}>
          <span style={{ fontSize: 13, fontFamily: "monospace", color: inColor }}>+{fmt(section.total_inflows)}</span>
          <span style={{ fontSize: 13, fontFamily: "monospace", color: outColor }}>−{fmt(section.total_outflows)}</span>
          <span style={{ fontSize: 14, fontFamily: "monospace", fontWeight: 700, color: section.net >= 0 ? COLORS.green : COLORS.red }}>Net: {fmt(section.net)}</span>
          <span style={{ fontSize: 11, color: COLORS.muted }}>{open ? "▲" : "▼"}</span>
        </div>
      </div>
      {open && (
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table style={{ width: "100%", borderCollapse: "collapse" }}>
          <tbody>
            {section.inflows.map((r, i) => (
              <tr key={`in-${i}`} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}>
                <td style={{ padding: "8px 20px", fontSize: 12, color: COLORS.muted, width: 100 }}>{r.date}</td>
                <td style={{ padding: "8px 16px", fontSize: 13, color: COLORS.text }}>{r.description}</td>
                <td style={{ padding: "8px 20px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, color: inColor, fontWeight: 500 }}>+{fmt(r.amount)}</td>
              </tr>
            ))}
            {section.outflows.map((r, i) => (
              <tr key={`out-${i}`} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}>
                <td style={{ padding: "8px 20px", fontSize: 12, color: COLORS.muted }}>{r.date}</td>
                <td style={{ padding: "8px 16px", fontSize: 13, color: COLORS.text }}>{r.description}</td>
                <td style={{ padding: "8px 20px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, color: outColor, fontWeight: 500 }}>−{fmt(r.amount)}</td>
              </tr>
            ))}
            {section.inflows.length + section.outflows.length === 0 && (
              <tr><td colSpan={3} style={{ padding: "20px", textAlign: "center" as const, color: COLORS.muted, fontSize: 13 }}>No activity</td></tr>
            )}
            <tr style={{ background: COLORS.subtle, borderTop: `2px solid ${COLORS.border}` }}>
              <td colSpan={2} style={{ padding: "10px 20px", fontWeight: 700, fontSize: 13 }}>Net {title}</td>
              <td style={{ padding: "10px 20px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, fontSize: 14, color: section.net >= 0 ? COLORS.green : COLORS.red }}>{fmt(section.net)}</td>
            </tr>
          </tbody>
        </table></div>
      )}
    </div>
  );
}

export default function CashFlowPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<CashFlowReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const d = new Date();
    setFromDate(`${d.getFullYear()}-04-01`);
    setToDate(d.toISOString().slice(0, 10));
    getClients().then(c => { setClients(c); if (c.length) setClientId(c[0].id); }).catch(() => {});
  }, []);

  const load = async () => {
    if (!clientId) return;
    setLoading(true); setError(null);
    try { setReport(await reportFetch(`/api/v1/reports/cash-flow?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };

  useEffect(() => { if (clientId && fromDate) load(); }, [clientId]);
  const inp = { height: 34, padding: "0 10px", borderRadius: 7, border: `1px solid ${COLORS.border}`, fontSize: 13, background: "#fff", outline: "none" } as const;

  return (
    <div style={{ minHeight: "100vh", background: COLORS.bg }}>
      <Topbar title="Cash Flow Statement" subtitle="Live Tally data · Operating · Investing · Financing"
        actions={<button onClick={load} style={{ display: "flex", alignItems: "center", gap: 6, height: 32, padding: "0 14px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}><RefreshCw size={12} /> Refresh</button>} />
      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: 16 }}>
        <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, padding: "16px 20px", display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" as const }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Client</label>
            <select value={clientId} onChange={e => setClientId(e.target.value)} style={{ ...inp, minWidth: 180 }}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          {[["From", fromDate, setFromDate], ["To", toDate, setToDate]].map(([lbl, val, set]) => (
            <div key={lbl as string} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <label style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>{lbl as string}</label>
              <input type="date" value={val as string} onChange={e => (set as (v: string) => void)(e.target.value)} style={inp} />
            </div>
          ))}
          <button onClick={load} style={{ height: 34, padding: "0 16px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 7, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>Load</button>
        </div>

        {report && (
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            {[
              { label: "Operating Cash Flow", value: report.operating.net, },
              { label: "Investing Cash Flow", value: report.investing.net, },
              { label: "Financing Cash Flow", value: report.financing.net, },
              { label: "Net Change in Cash", value: report.net_change, big: true },
            ].map(({ label, value, big }) => (
              <div key={label} style={{ flex: 1, padding: "18px 20px", background: big ? (value >= 0 ? "#f0fdf4" : "#fef2f2") : COLORS.card, border: `1px solid ${big ? (value >= 0 ? "#bbf7d0" : "#fecaca") : COLORS.border}`, borderRadius: 12 } as React.CSSProperties}>
                <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>{label}</div>
                <div style={{ fontSize: big ? 24 : 20, fontWeight: 700, fontFamily: "monospace", color: value >= 0 ? COLORS.green : COLORS.red }}>{value >= 0 ? "+" : "−"}AED {fmt(Math.abs(value))}</div>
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
