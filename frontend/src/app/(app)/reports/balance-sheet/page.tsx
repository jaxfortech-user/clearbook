"use client";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch, COLORS } from "@/lib/report-utils";
import { RefreshCw, AlertCircle, TrendingUp } from "lucide-react";

interface BSRow { name: string; amount: number; }
interface BalanceSheet {
  as_of_date: string; assets: BSRow[]; liabilities: BSRow[]; equity: BSRow[];
  total_assets: number; total_liabilities: number; total_equity: number;
  total_liabilities_and_equity: number; balanced: boolean;
}

function KPI({ label, value, color }: { label: string; value: number; color: string }) {
  return (
    <div style={{ padding: "20px 24px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, flex: "1 1 180px" }}>
      <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>{label}</div>
      <div style={{ fontSize: 24, fontWeight: 700, fontFamily: "monospace", color }}>{fmt(value)}</div>
      <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 4 }}>AED</div>
    </div>
  );
}

function Section({ title, rows, color }: { title: string; rows: BSRow[]; color: string }) {
  return (
    <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
      <div style={{ padding: "12px 20px", background: `${color}10`, borderBottom: `1px solid ${color}25` }}>
        <span style={{ fontSize: 12, fontWeight: 700, color, textTransform: "uppercase" as const, letterSpacing: "0.06em" }}>{title}</span>
      </div>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table style={{ width: "100%", borderCollapse: "collapse" }}>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}
              onMouseEnter={e => (e.currentTarget.style.background = COLORS.subtle)}
              onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
              <td style={{ padding: "10px 20px", fontSize: 13, color: COLORS.text }}>{r.name}</td>
              <td style={{ padding: "10px 20px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, fontWeight: 500, color: COLORS.text }}>{fmt(r.amount)}</td>
            </tr>
          ))}
          {rows.length === 0 && (
            <tr><td colSpan={2} style={{ padding: "20px", textAlign: "center" as const, color: COLORS.muted, fontSize: 13 }}>No entries</td></tr>
          )}
          <tr style={{ background: `${color}08`, borderTop: `2px solid ${color}30` }}>
            <td style={{ padding: "12px 20px", fontWeight: 700, fontSize: 13, color }}>Total {title}</td>
            <td style={{ padding: "12px 20px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, fontSize: 14, color }}>{fmt(rows.reduce((s, r) => s + r.amount, 0))}</td>
          </tr>
        </tbody>
      </table></div>
    </div>
  );
}

export default function BalanceSheetPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [asOfDate, setAsOfDate] = useState("");
  const [report, setReport] = useState<BalanceSheet | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setAsOfDate(new Date().toISOString().slice(0, 10));
    getClients().then(c => { setClients(c); if (c.length) setClientId(c[0].id); }).catch(() => {});
  }, []);

  const load = async () => {
    if (!clientId) return;
    setLoading(true); setError(null);
    try { setReport(await reportFetch(`/api/v1/reports/balance-sheet?client_id=${clientId}&as_of_date=${asOfDate}`)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };

  useEffect(() => { if (clientId && asOfDate) load(); }, [clientId]);

  const inp = { height: 34, padding: "0 10px", borderRadius: 7, border: `1px solid ${COLORS.border}`, fontSize: 13, background: "#fff", outline: "none" } as const;

  return (
    <div style={{ minHeight: "100vh", background: COLORS.bg }}>
      <Topbar title="Balance Sheet" subtitle="Live Tally data · Assets · Liabilities · Equity"
        actions={<button onClick={load} style={{ display: "flex", alignItems: "center", gap: 6, height: 32, padding: "0 14px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}><RefreshCw size={12} /> Refresh</button>} />
      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: 16 }}>
        {/* Controls */}
        <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, padding: "16px 20px", display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" as const }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Client</label>
            <select value={clientId} onChange={e => setClientId(e.target.value)} style={{ ...inp, minWidth: 200 }}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>As of Date</label>
            <input type="date" value={asOfDate} onChange={e => setAsOfDate(e.target.value)} style={inp} />
          </div>
          <button onClick={load} style={{ height: 34, padding: "0 16px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 7, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>Load</button>
        </div>

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Computing Balance Sheet…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && (<>
          {/* KPI row */}
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            <KPI label="Total Assets" value={report.total_assets} color={COLORS.primary} />
            <KPI label="Total Liabilities" value={report.total_liabilities} color={COLORS.red} />
            <KPI label="Total Equity" value={report.total_equity} color={COLORS.green} />
            <div style={{ padding: "20px 24px", background: report.balanced ? "#f0fdf4" : "#fef2f2", border: `1px solid ${report.balanced ? "#bbf7d0" : "#fecaca"}`, borderRadius: 12, flex: "1 1 180px", display: "flex", flexDirection: "column", justifyContent: "center" }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Balance Check</div>
              <div style={{ fontSize: 20, fontWeight: 700, color: report.balanced ? COLORS.green : COLORS.red }}>{report.balanced ? "✓ Balanced" : "⚠ Out of balance"}</div>
            </div>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: 12 }}>
            <Section title="Assets" rows={report.assets} color={COLORS.primary} />
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <Section title="Liabilities" rows={report.liabilities} color={COLORS.red} />
              <Section title="Equity" rows={report.equity} color={COLORS.green} />
            </div>
          </div>

          <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "14px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span style={{ fontSize: 11, color: COLORS.muted }}>As of {report.as_of_date} · Source: live Tally balances</span>
            <span style={{ fontSize: 13, color: COLORS.muted }}>Assets = Liabilities + Equity: <b style={{ color: report.balanced ? COLORS.green : COLORS.red }}>{fmt(report.total_assets)} = {fmt(report.total_liabilities_and_equity)}</b></span>
          </div>
        </>)}
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
