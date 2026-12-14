"use client";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch, COLORS, STATUS_PILL } from "@/lib/report-utils";
import { RefreshCw, AlertCircle, FileText } from "lucide-react";

interface TIRRow { date: string; voucher_id: string; invoice_no: string; party: string; narration: string; taxable_amount: number; vat_amount: number; gross_amount: number; currency: string; status: string; }
interface TIRReport { from_date: string; to_date: string; rows: TIRRow[]; summary: { count: number; total_taxable: number; total_vat: number; total_gross: number; }; }

export default function TaxInvoiceRegisterPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<TIRReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");

  useEffect(() => {
    const d = new Date();
    setFromDate(`${d.getFullYear()}-04-01`);
    setToDate(d.toISOString().slice(0, 10));
    getClients().then(c => { setClients(c); if (c.length) setClientId(c[0].id); }).catch(() => {});
  }, []);

  const load = async () => {
    if (!clientId) return;
    setLoading(true); setError(null);
    try { setReport(await reportFetch(`/api/v1/reports/tax-invoice-register?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };

  useEffect(() => { if (clientId && fromDate) load(); }, [clientId]);

  const rows = (report?.rows ?? []).filter(r =>
    !search || r.party.toLowerCase().includes(search.toLowerCase()) || r.invoice_no.toLowerCase().includes(search.toLowerCase())
  );

  const inp = { height: 34, padding: "0 10px", borderRadius: 7, border: `1px solid ${COLORS.border}`, fontSize: 13, background: "#fff", outline: "none" } as const;
  const th = { padding: "9px 16px", textAlign: "left" as const, fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em", whiteSpace: "nowrap" as const };

  return (
    <div style={{ minHeight: "100vh", background: COLORS.bg }}>
      <Topbar title="Tax Invoice Register" subtitle="Live Tally data · Output VAT · Sales Invoices"
        actions={<button onClick={load} style={{ display: "flex", alignItems: "center", gap: 6, height: 32, padding: "0 14px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}><RefreshCw size={12} /> Refresh</button>} />
      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: 16 }}>
        {/* Controls */}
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
          <input placeholder="Search party / invoice…" value={search} onChange={e => setSearch(e.target.value)} style={{ ...inp, marginLeft: "auto", width: 220 }} />
        </div>

        {/* KPI summary */}
        {report && (
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            {[
              { label: "Invoices", value: report.summary.count, isCount: true, color: COLORS.primary },
              { label: "Taxable Amount", value: report.summary.total_taxable, color: COLORS.text },
              { label: "Output VAT (5%)", value: report.summary.total_vat, color: COLORS.amber },
              { label: "Gross Total", value: report.summary.total_gross, color: COLORS.green },
            ].map(({ label, value, isCount, color }) => (
              <div key={label} style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
                <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>{label}</div>
                <div style={{ fontSize: 22, fontWeight: 700, fontFamily: "monospace", color }}>{isCount ? value : `AED ${fmt(value as number)}`}</div>
              </div>
            ))}
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Loading register…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && (
          <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
            <div style={{ overflowX: "auto" as const }}>
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr style={{ background: COLORS.bg, borderBottom: `1px solid ${COLORS.border}` }}>
                    <th style={th}>Date</th>
                    <th style={th}>Invoice No</th>
                    <th style={th}>Party / Customer</th>
                    <th style={th}>Narration</th>
                    <th style={{ ...th, textAlign: "right" as const }}>Taxable (AED)</th>
                    <th style={{ ...th, textAlign: "right" as const }}>VAT (AED)</th>
                    <th style={{ ...th, textAlign: "right" as const }}>Gross (AED)</th>
                    <th style={th}>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, i) => {
                    const pill = STATUS_PILL[r.status] ?? { bg: "#f5f5f5", color: "#737373" };
                    return (
                      <tr key={i} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}
                        onMouseEnter={e => (e.currentTarget.style.background = COLORS.subtle)}
                        onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
                        <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.muted, whiteSpace: "nowrap" as const }}>{r.date}</td>
                        <td style={{ padding: "9px 16px", fontSize: 12, fontFamily: "monospace", color: COLORS.primary }}>{r.invoice_no}</td>
                        <td style={{ padding: "9px 16px", fontSize: 13, color: COLORS.text, maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.party}</td>
                        <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.muted, maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.narration}</td>
                        <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13 }}>{fmt(r.taxable_amount)}</td>
                        <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, color: COLORS.amber, fontWeight: 600 }}>{fmt(r.vat_amount)}</td>
                        <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, fontWeight: 600 }}>{fmt(r.gross_amount)}</td>
                        <td style={{ padding: "9px 16px" }}><span style={{ padding: "2px 8px", borderRadius: 4, fontSize: 11, fontWeight: 600, background: pill.bg, color: pill.color }}>{r.status.replace(/_/g, " ")}</span></td>
                      </tr>
                    );
                  })}
                  {rows.length === 0 && !loading && (
                    <tr><td colSpan={8} style={{ padding: "40px", textAlign: "center" as const, color: COLORS.muted, fontSize: 13 }}>No sales invoices found for this period</td></tr>
                  )}
                </tbody>
                {rows.length > 0 && (
                  <tfoot>
                    <tr style={{ background: "#f0f4ff", borderTop: `2px solid ${COLORS.border}` }}>
                      <td colSpan={4} style={{ padding: "11px 16px", fontWeight: 700, fontSize: 13 }}>Total ({rows.length} invoices)</td>
                      <td style={{ padding: "11px 16px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, fontSize: 13 }}>{fmt(rows.reduce((s, r) => s + r.taxable_amount, 0))}</td>
                      <td style={{ padding: "11px 16px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, fontSize: 13, color: COLORS.amber }}>{fmt(rows.reduce((s, r) => s + r.vat_amount, 0))}</td>
                      <td style={{ padding: "11px 16px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, fontSize: 13, color: COLORS.green }}>{fmt(rows.reduce((s, r) => s + r.gross_amount, 0))}</td>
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
