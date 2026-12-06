"use client";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch, COLORS, STATUS_PILL } from "@/lib/report-utils";
import { RefreshCw, AlertCircle } from "lucide-react";

interface VRRow { date: string; voucher_id: string; type: string; ref: string; party: string; narration: string; amount: number; tax: number; currency: string; status: string; approved_by: string; }
interface VRReport { from_date: string; to_date: string; rows: VRRow[]; summary: { total_vouchers: number; total_amount: number; by_type: { type: string; count: number; amount: number }[] }; }

export default function VoucherRegisterPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<VRReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [filterStatus, setFilterStatus] = useState("");

  useEffect(() => {
    const d = new Date();
    setFromDate(`${d.getFullYear()}-04-01`);
    setToDate(d.toISOString().slice(0, 10));
    getClients().then(c => { setClients(c); if (c.length) setClientId(c[0].id); }).catch(() => {});
  }, []);

  const load = async () => {
    if (!clientId) return;
    setLoading(true); setError(null);
    try { setReport(await reportFetch(`/api/v1/reports/voucher-register?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };

  useEffect(() => { if (clientId && fromDate) load(); }, [clientId]);

  const rows = (report?.rows ?? []).filter(r =>
    (!search || r.party.toLowerCase().includes(search.toLowerCase()) || r.ref.toLowerCase().includes(search.toLowerCase()) || r.type.toLowerCase().includes(search.toLowerCase())) &&
    (!filterStatus || r.status === filterStatus)
  );

  const inp = { height: 34, padding: "0 10px", borderRadius: 7, border: `1px solid ${COLORS.border}`, fontSize: 13, background: "#fff", outline: "none" } as const;
  const th = { padding: "9px 14px", textAlign: "left" as const, fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em", whiteSpace: "nowrap" as const };

  return (
    <div style={{ minHeight: "100vh", background: COLORS.bg }}>
      <Topbar title="Voucher Register" subtitle="Full audit trail of all vouchers"
        actions={<button onClick={load} style={{ display: "flex", alignItems: "center", gap: 6, height: 32, padding: "0 14px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}><RefreshCw size={12} /> Refresh</button>} />
      <div style={{ padding: "24px 28px", display: "flex", flexDirection: "column", gap: 16 }}>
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
          <select value={filterStatus} onChange={e => setFilterStatus(e.target.value)} style={{ ...inp, marginLeft: "auto" }}>
            <option value="">All Statuses</option>
            <option value="approved">Approved</option>
            <option value="synced_to_tally">Synced to Tally</option>
            <option value="pending_approval">Pending Approval</option>
            <option value="draft">Draft</option>
          </select>
          <input placeholder="Search…" value={search} onChange={e => setSearch(e.target.value)} style={{ ...inp, width: 180 }} />
        </div>

        {report && (
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            <div style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Total Vouchers</div>
              <div style={{ fontSize: 24, fontWeight: 700, color: COLORS.primary }}>{report.summary.total_vouchers}</div>
            </div>
            <div style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>Total Amount</div>
              <div style={{ fontSize: 24, fontWeight: 700, fontFamily: "monospace", color: COLORS.text }}>AED {fmt(report.summary.total_amount)}</div>
            </div>
            <div style={{ flex: 2, padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
              <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 10 }}>By Type</div>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap" as const }}>
                {report.summary.by_type.map(t => (
                  <span key={t.type} style={{ fontSize: 12, padding: "2px 10px", borderRadius: 20, background: `${COLORS.primary}15`, color: COLORS.primary }}>
                    {t.type.replace(/_/g, " ")}: <b>{t.count}</b>
                  </span>
                ))}
              </div>
            </div>
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #ebebeb", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Loading register…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && (
          <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
            <div style={{ overflowX: "auto" as const }}>
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr style={{ background: COLORS.bg, borderBottom: `1px solid ${COLORS.border}` }}>
                    <th style={th}>Date</th><th style={th}>Type</th><th style={th}>Reference</th>
                    <th style={th}>Party</th><th style={th}>Narration</th>
                    <th style={{ ...th, textAlign: "right" as const }}>Amount (AED)</th>
                    <th style={th}>Status</th><th style={th}>Approved By</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, i) => {
                    const pill = STATUS_PILL[r.status] ?? { bg: "#f5f5f5", color: "#737373" };
                    return (
                      <tr key={i} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}
                        onMouseEnter={e => (e.currentTarget.style.background = COLORS.subtle)}
                        onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
                        <td style={{ padding: "9px 14px", fontSize: 12, color: COLORS.muted, whiteSpace: "nowrap" as const }}>{r.date}</td>
                        <td style={{ padding: "9px 14px", fontSize: 12 }}>{r.type.replace(/_/g, " ")}</td>
                        <td style={{ padding: "9px 14px", fontSize: 12, fontFamily: "monospace", color: COLORS.primary }}>{r.ref}</td>
                        <td style={{ padding: "9px 14px", fontSize: 13, maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.party}</td>
                        <td style={{ padding: "9px 14px", fontSize: 12, color: COLORS.muted, maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.narration}</td>
                        <td style={{ padding: "9px 14px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, fontWeight: 500 }}>{fmt(r.amount)}</td>
                        <td style={{ padding: "9px 14px" }}><span style={{ padding: "2px 8px", borderRadius: 4, fontSize: 11, fontWeight: 600, background: pill.bg, color: pill.color }}>{r.status.replace(/_/g, " ")}</span></td>
                        <td style={{ padding: "9px 14px", fontSize: 12, color: COLORS.muted }}>{r.approved_by}</td>
                      </tr>
                    );
                  })}
                  {rows.length === 0 && <tr><td colSpan={8} style={{ padding: "40px", textAlign: "center" as const, color: COLORS.muted }}>No vouchers found</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
