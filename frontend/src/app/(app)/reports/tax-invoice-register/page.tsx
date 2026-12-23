"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { localToday, useReportRequest } from "@/lib/use-tally-report";
import { api } from "@/lib/api";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import finance from "@/components/finance-report.module.css";
import { getClients, type Client } from "@/lib/api";
import { fmt, COLORS, STATUS_PILL } from "@/lib/report-utils";
import { RefreshCw, AlertCircle, FileText } from "lucide-react";

interface TIRRow { date: string; voucher_id: string; invoice_no: string; party: string; narration: string; taxable_amount: number; vat_amount: number; gross_amount: number; currency: string; status: string; }
interface TIRReport { from_date: string; to_date: string; rows: TIRRow[]; summary: { count: number; total_taxable: number; total_vat: number; total_gross: number; }; }

export default function TaxInvoiceRegisterPage() {
  const startRequest = useReportRequest();
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<TIRReport | null>(null);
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
    try { setReport(await api.get(`/api/v1/reports/tax-invoice-register?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`, signal)); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };



  const rows = (report?.rows ?? []).filter(r =>
    !search || r.party.toLowerCase().includes(search.toLowerCase()) || r.invoice_no.toLowerCase().includes(search.toLowerCase())
  );

  const th = { textAlign: "left" as const };

  return (
    <div className={finance.page}>
      <Topbar title="Sales Register" subtitle="Live Tally data · Output VAT · Sales Invoices"
        actions={<button disabled={loading || !clientId || !fromDate || !toDate || fromDate > toDate} onClick={load} className={finance.action}><RefreshCw size={12} /> Read Tally</button>} />
      <div className={finance.workspace}>
        {/* Controls */}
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
          <input placeholder="Search party / invoice…" value={search} onChange={e => setSearch(e.target.value)} style={{ marginLeft: "auto", width: 220 }} />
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
              <div key={label} className={finance.metric}>
                <div className={finance.metricLabel}>{label}</div>
                <div className={finance.metricValue}>{isCount ? value : `AED ${fmt(value as number)}`}</div>
              </div>
            ))}
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Loading register…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && report && (
          <div className={finance.panel}>
            <header className={finance.panelHeader}><h2 className={finance.panelTitle}>Sales invoices</h2></header>
            <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable report table">
              <table className={finance.table}>
                <thead>
                  <tr style={{ background: COLORS.bg, borderBottom: `1px solid ${COLORS.border}` }}>
                    <th scope="col">Date</th>
                    <th scope="col">Invoice No</th>
                    <th scope="col">Party / Customer</th>
                    <th scope="col">Narration</th>
                    <th scope="col" style={{ ...th, textAlign: "right" as const }}>Taxable (AED)</th>
                    <th scope="col" style={{ ...th, textAlign: "right" as const }}>VAT (AED)</th>
                    <th scope="col" style={{ ...th, textAlign: "right" as const }}>Gross (AED)</th>
                    <th scope="col">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, i) => {
                    const pill = STATUS_PILL[r.status] ?? { bg: "#f5f5f5", color: "#737373" };
                    return (
                      <tr key={i} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}>
                        <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.muted, whiteSpace: "nowrap" as const }}>{r.date}</td>
                        <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.primary }}>{r.invoice_no}</td>
                        <td style={{ padding: "9px 16px", fontSize: 13, color: COLORS.text, maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.party}</td>
                        <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.muted, maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.narration}</td>
                        <td style={{ padding: "9px 16px", textAlign: "right" as const, fontSize: 13 }}>{fmt(r.taxable_amount)}</td>
                        <td style={{ padding: "9px 16px", textAlign: "right" as const, fontSize: 13, color: COLORS.amber, fontWeight: 600 }}>{fmt(r.vat_amount)}</td>
                        <td style={{ padding: "9px 16px", textAlign: "right" as const, fontSize: 13, fontWeight: 600 }}>{fmt(r.gross_amount)}</td>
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
                      <td style={{ padding: "11px 16px", textAlign: "right" as const, fontWeight: 700, fontSize: 13 }}>{fmt(rows.reduce((s, r) => s + r.taxable_amount, 0))}</td>
                      <td style={{ padding: "11px 16px", textAlign: "right" as const, fontWeight: 700, fontSize: 13, color: COLORS.amber }}>{fmt(rows.reduce((s, r) => s + r.vat_amount, 0))}</td>
                      <td style={{ padding: "11px 16px", textAlign: "right" as const, fontWeight: 700, fontSize: 13, color: COLORS.green }}>{fmt(rows.reduce((s, r) => s + r.gross_amount, 0))}</td>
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
