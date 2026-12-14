"use client";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch, COLORS } from "@/lib/report-utils";
import { RefreshCw, AlertCircle } from "lucide-react";

interface ExpRow { category: string; amount: number; count: number; }
interface ExpReport { from_date: string; to_date: string; total_expenses: number; by_category: ExpRow[]; by_month: { month: string; amount: number }[]; transaction_count: number; }

function Bar({ value, max, color }: { value: number; max: number; color: string }) {
  const pct = max > 0 ? (value / max) * 100 : 0;
  return <div style={{ height: 8, background: `${color}20`, borderRadius: 4, overflow: "hidden", flex: 1 }}><div style={{ height: "100%", width: `${pct}%`, background: color, borderRadius: 4, transition: "width 0.5s" }} /></div>;
}

const CAT_COLORS = ["#2f52c4", "#059669", "#b45309", "#dc2626", "#7c3aed", "#0891b2", "#db2777", "#65a30d"];

export default function ExpenseAnalysisPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<ExpReport | null>(null);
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
    try { setReport(await reportFetch(`/api/v1/reports/expense-analysis?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };

  useEffect(() => { if (clientId && fromDate) load(); }, [clientId]);

  const rows = report?.by_category ?? [];
  const maxVal = Math.max(...rows.map(r => r.amount), 1);
  const inp = { height: 34, padding: "0 10px", borderRadius: 7, border: `1px solid ${COLORS.border}`, fontSize: 13, background: "#fff", outline: "none" } as const;

  return (
    <div style={{ minHeight: "100vh", background: COLORS.bg }}>
      <Topbar title="Expense Analysis" subtitle="Live Tally data · Spending breakdown by category"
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
            <div style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Total Expenses</div>
              <div style={{ fontSize: 24, fontWeight: 700, fontFamily: "monospace", color: COLORS.red }}>AED {fmt(report.total_expenses)}</div>
            </div>
            <div style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Categories</div>
              <div style={{ fontSize: 24, fontWeight: 700, color: COLORS.primary }}>{rows.length}</div>
            </div>
            <div style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Largest Category</div>
              <div style={{ fontSize: 16, fontWeight: 700, color: COLORS.text, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{rows[0]?.category ?? "—"}</div>
              {rows[0] && <div style={{ fontSize: 12, color: COLORS.muted, marginTop: 4 }}>AED {fmt(rows[0].amount)} · {report.total_expenses > 0 ? ((rows[0].amount / report.total_expenses) * 100).toFixed(1) : 0}%</div>}
            </div>
            <div style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Total Transactions</div>
              <div style={{ fontSize: 24, fontWeight: 700, color: COLORS.text }}>{report.transaction_count}</div>
            </div>
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Analysing expenses…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && rows.length > 0 && (
          <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
            <div style={{ padding: "14px 20px", borderBottom: `1px solid ${COLORS.border}` }}>
              <span style={{ fontSize: 13, fontWeight: 600 }}>Expenses by Category</span>
            </div>
            <div style={{ padding: "8px 0" }}>
              {rows.map((r, i) => {
                const color = CAT_COLORS[i % CAT_COLORS.length];
                const pct = report.total_expenses > 0 ? ((r.amount / report.total_expenses) * 100).toFixed(1) : "0.0";
                return (
                  <div key={r.category} className="layout-grid" style={{ padding: "10px 20px", display: "grid", gridTemplateColumns: "200px 1fr 140px 60px 80px", gap: 16, alignItems: "center" }}
                    onMouseEnter={e => (e.currentTarget.style.background = COLORS.subtle)}
                    onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
                    <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 8 }}>
                      <div style={{ width: 10, height: 10, borderRadius: "50%", background: color, flexShrink: 0 }} />
                      <span style={{ fontSize: 13, color: COLORS.text, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.category}</span>
                    </div>
                    <Bar value={r.amount} max={maxVal} color={color} />
                    <span style={{ fontSize: 13, fontFamily: "monospace", fontWeight: 600, textAlign: "right" as const, color: COLORS.red }}>AED {fmt(r.amount)}</span>
                    <span style={{ fontSize: 12, color: COLORS.muted, textAlign: "right" as const }}>{pct}%</span>
                    <span style={{ fontSize: 12, color: COLORS.muted, textAlign: "right" as const }}>{r.count} txn{r.count !== 1 ? "s" : ""}</span>
                  </div>
                );
              })}
            </div>
            <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "12px 20px", borderTop: `2px solid ${COLORS.border}`, background: COLORS.subtle, display: "flex", justifyContent: "space-between" }}>
              <span style={{ fontSize: 13, fontWeight: 700 }}>Total</span>
              <span style={{ fontSize: 14, fontFamily: "monospace", fontWeight: 700, color: COLORS.red }}>AED {fmt(report.total_expenses)}</span>
            </div>
          </div>
        )}

        {!loading && report && rows.length === 0 && (
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10, padding: "60px 0" }}>
            <span style={{ fontSize: 13, color: COLORS.muted }}>No expense data for this period</span>
          </div>
        )}
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
