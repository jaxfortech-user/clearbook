"use client";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch, COLORS } from "@/lib/report-utils";
import { RefreshCw, AlertCircle } from "lucide-react";

interface OsRow { date: string; voucher_id: string; invoice_no: string; party: string; gross_amount: number; paid_amount: number; outstanding: number; days_overdue: number; currency: string; }
interface OsReport { as_of: string; rows: OsRow[]; summary: { total_outstanding: number; count: number; overdue_30: number; overdue_60: number; overdue_90: number; overdue_90_plus: number; }; }

function OverduePill({ days }: { days: number }) {
  if (days <= 0) return <span style={{ padding: "2px 8px", borderRadius: 4, fontSize: 11, fontWeight: 600, background: "#d1fae5", color: "#059669" }}>Current</span>;
  if (days <= 30) return <span style={{ padding: "2px 8px", borderRadius: 4, fontSize: 11, fontWeight: 600, background: "#fef3c7", color: "#b45309" }}>{days}d</span>;
  if (days <= 60) return <span style={{ padding: "2px 8px", borderRadius: 4, fontSize: 11, fontWeight: 600, background: "#fed7aa", color: "#c2410c" }}>{days}d</span>;
  return <span style={{ padding: "2px 8px", borderRadius: 4, fontSize: 11, fontWeight: 600, background: "#fee2e2", color: "#dc2626" }}>{days}d</span>;
}

export default function OutstandingPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [report, setReport] = useState<OsReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<"overdue" | "amount">("overdue");

  useEffect(() => {
    getClients().then(c => { setClients(c); if (c.length) setClientId(c[0].id); }).catch(() => {});
  }, []);

  const load = async () => {
    if (!clientId) return;
    setLoading(true); setError(null);
    try { setReport(await reportFetch(`/api/v1/reports/outstanding?client_id=${clientId}`)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };

  useEffect(() => { if (clientId) load(); }, [clientId]);

  const rows = (report?.rows ?? [])
    .filter(r => !search || r.party.toLowerCase().includes(search.toLowerCase()) || r.invoice_no.toLowerCase().includes(search.toLowerCase()))
    .sort((a, b) => sort === "overdue" ? b.days_overdue - a.days_overdue : b.outstanding - a.outstanding);

  const inp = { height: 34, padding: "0 10px", borderRadius: 7, border: `1px solid ${COLORS.border}`, fontSize: 13, background: "#fff", outline: "none" } as const;
  const th = { padding: "9px 16px", textAlign: "left" as const, fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em", whiteSpace: "nowrap" as const };
  const tab = (active: boolean) => ({ padding: "5px 14px", borderRadius: 6, fontSize: 12.5, fontWeight: 600, cursor: "pointer" as const, border: "none", background: active ? COLORS.primary : "transparent", color: active ? "#fff" : COLORS.text });

  const s = report?.summary;

  return (
    <div style={{ minHeight: "100vh", background: COLORS.bg }}>
      <Topbar title="Outstanding Invoices" subtitle="Live Tally bill allocations · Unpaid sales invoices"
        actions={<button onClick={load} style={{ display: "flex", alignItems: "center", gap: 6, height: 32, padding: "0 14px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}><RefreshCw size={12} /> Refresh</button>} />
      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: 16 }}>
        <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, padding: "16px 20px", display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" as const }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Client</label>
            <select value={clientId} onChange={e => setClientId(e.target.value)} style={{ ...inp, minWidth: 180 }}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <button onClick={load} style={{ height: 34, padding: "0 16px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 7, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>Load</button>
          <div style={{ flexWrap: "wrap", minWidth: 0,  marginLeft: "auto", display: "flex", gap: 4, background: COLORS.subtle, borderRadius: 8, padding: 3 }}>
            <button onClick={() => setSort("overdue")} style={tab(sort === "overdue")}>By Overdue</button>
            <button onClick={() => setSort("amount")} style={tab(sort === "amount")}>By Amount</button>
          </div>
          <input placeholder="Search party / invoice…" value={search} onChange={e => setSearch(e.target.value)} style={{ ...inp, width: 220 }} />
        </div>

        {s && (
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            <div style={{ flex: 2, padding: "18px 20px", background: "#fff8f8", border: "1px solid #fca5a5", borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Total Outstanding</div>
              <div style={{ fontSize: 26, fontWeight: 700, fontFamily: "monospace", color: COLORS.red }}>AED {fmt(s.total_outstanding)}</div>
              <div style={{ fontSize: 12, color: COLORS.muted, marginTop: 4 }}>{s.count} unpaid invoice{s.count !== 1 ? "s" : ""}</div>
            </div>
            {[
              { label: "0–30 days", value: s.overdue_30, color: COLORS.amber },
              { label: "31–60 days", value: s.overdue_60, color: "#c2410c" },
              { label: "61–90 days", value: s.overdue_90, color: COLORS.red },
              { label: "90+ days", value: s.overdue_90_plus, color: "#7f1d1d" },
            ].map(({ label, value, color }) => (
              <div key={label} style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
                <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>{label}</div>
                <div style={{ fontSize: 20, fontWeight: 700, fontFamily: "monospace", color }}>AED {fmt(value)}</div>
              </div>
            ))}
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Loading outstanding invoices…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && (
          <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
            {report.as_of && <div style={{ padding: "10px 20px", background: COLORS.subtle, borderBottom: `1px solid ${COLORS.border}`, fontSize: 12, color: COLORS.muted }}>As of {report.as_of}</div>}
            <div style={{ overflowX: "auto" as const }}>
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr style={{ background: COLORS.bg, borderBottom: `1px solid ${COLORS.border}` }}>
                    <th style={th}>Date</th><th style={th}>Invoice No</th><th style={th}>Party</th>
                    <th style={{ ...th, textAlign: "right" as const }}>Invoice (AED)</th>
                    <th style={{ ...th, textAlign: "right" as const }}>Paid (AED)</th>
                    <th style={{ ...th, textAlign: "right" as const }}>Outstanding (AED)</th>
                    <th style={th}>Overdue</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, i) => (
                    <tr key={i} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}
                      onMouseEnter={e => (e.currentTarget.style.background = COLORS.subtle)}
                      onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
                      <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.muted, whiteSpace: "nowrap" as const }}>{r.date}</td>
                      <td style={{ padding: "9px 16px", fontSize: 12, fontFamily: "monospace", color: COLORS.primary }}>{r.invoice_no}</td>
                      <td style={{ padding: "9px 16px", fontSize: 13, maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.party}</td>
                      <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13 }}>{fmt(r.gross_amount)}</td>
                      <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, color: COLORS.green }}>{r.paid_amount > 0 ? fmt(r.paid_amount) : "—"}</td>
                      <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, fontWeight: 700, color: COLORS.red }}>{fmt(r.outstanding)}</td>
                      <td style={{ padding: "9px 16px" }}><OverduePill days={r.days_overdue} /></td>
                    </tr>
                  ))}
                  {rows.length === 0 && <tr><td colSpan={7} style={{ padding: "40px", textAlign: "center" as const, color: COLORS.muted, fontSize: 13 }}>No outstanding invoices</td></tr>}
                </tbody>
                {rows.length > 0 && (
                  <tfoot>
                    <tr style={{ background: "#fff8f8", borderTop: `2px solid ${COLORS.border}` }}>
                      <td colSpan={5} style={{ padding: "11px 16px", fontWeight: 700, fontSize: 13 }}>Total Outstanding ({rows.length} invoices)</td>
                      <td style={{ padding: "11px 16px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, fontSize: 14, color: COLORS.red }}>{fmt(rows.reduce((s, r) => s + r.outstanding, 0))}</td>
                      <td />
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>
          </div>
        )}
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
