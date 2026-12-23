"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { localToday, useReportRequest } from "@/lib/use-tally-report";
import { api } from "@/lib/api";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import finance from "@/components/finance-report.module.css";
import { getClients, type Client } from "@/lib/api";
import { fmt, COLORS, STATUS_PILL } from "@/lib/report-utils";
import { RefreshCw, AlertCircle } from "lucide-react";

interface VRRow { date: string; voucher_id: string; type: string; ref: string; party: string; narration: string; amount: number; tax: number; currency: string; status: string; approved_by: string; }
interface VRReport { from_date: string; to_date: string; rows: VRRow[]; summary: { total_vouchers: number; total_amount: number; by_type: { type: string; count: number; amount: number }[] }; }

export default function VoucherRegisterPage() {
  const startRequest = useReportRequest();
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<VRReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");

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
    try { setReport(await api.get(`/api/v1/reports/voucher-register?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`, signal)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };



  const rows = (report?.rows ?? []).filter(r =>
    !search || r.party.toLowerCase().includes(search.toLowerCase()) || r.ref.toLowerCase().includes(search.toLowerCase()) || r.type.toLowerCase().includes(search.toLowerCase())
  );

  const th = { textAlign: "left" as const };

  return (
    <div className={finance.page}>
      <Topbar title="Voucher Register" subtitle="Live Tally vouchers · Jaxfor Finance approval status is not included"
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
          <span style={{ marginLeft: "auto", padding: "7px 10px", borderRadius: 7, background: "#eaf0fb", color: COLORS.primary, fontSize: 12, fontWeight: 600 }}>Live Tally data</span>
          <input placeholder="Search…" value={search} onChange={e => setSearch(e.target.value)} style={{ width: 180 }} />
        </div>

        {report && (
          <div style={{ flexWrap: "wrap",  display: "flex", gap: 12 }}>
            <div className={finance.metric}>
              <div className={finance.metricLabel}>Total Vouchers</div>
              <div style={{ fontSize: 24, fontWeight: 700, color: COLORS.primary }}>{report.summary.total_vouchers}</div>
            </div>
            <div className={finance.metric}>
              <div className={finance.metricLabel}>Total Amount</div>
              <div style={{ fontSize: 24, fontWeight: 700, color: COLORS.text }}>AED {fmt(report.summary.total_amount)}</div>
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

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Loading register…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && (
          <div className={finance.panel}>
            <header className={finance.panelHeader}><h2 className={finance.panelTitle}>Voucher entries</h2></header>
            <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable report table">
              <table className={finance.table}>
                <thead>
                  <tr style={{ background: COLORS.bg, borderBottom: `1px solid ${COLORS.border}` }}>
                    <th scope="col">Date</th><th scope="col">Type</th><th scope="col">Reference</th>
                    <th scope="col">Party</th><th scope="col">Narration</th>
                    <th scope="col" style={{ ...th, textAlign: "right" as const }}>Amount (AED)</th>
                    <th scope="col">Status</th><th scope="col">Approved By</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, i) => {
                    const pill = STATUS_PILL[r.status] ?? { bg: "#f5f5f5", color: "#737373" };
                    return (
                      <tr key={i} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}>
                        <td style={{ padding: "9px 14px", fontSize: 12, color: COLORS.muted, whiteSpace: "nowrap" as const }}>{r.date}</td>
                        <td style={{ padding: "9px 14px", fontSize: 12 }}>{r.type.replace(/_/g, " ")}</td>
                        <td style={{ padding: "9px 14px", fontSize: 12, color: COLORS.primary }}>{r.ref}</td>
                        <td style={{ padding: "9px 14px", fontSize: 13, maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.party}</td>
                        <td style={{ padding: "9px 14px", fontSize: 12, color: COLORS.muted, maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.narration}</td>
                        <td style={{ padding: "9px 14px", textAlign: "right" as const, fontSize: 13, fontWeight: 500 }}>{fmt(r.amount)}</td>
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
