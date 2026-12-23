"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { localToday, useReportRequest } from "@/lib/use-tally-report";
import { api } from "@/lib/api";

import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import finance from "@/components/finance-report.module.css";
import { getClients, type Client } from "@/lib/api";
import { RefreshCw } from "lucide-react";

function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

interface VatEntry {
  voucher_id: string;
  voucher_type: string;
  voucher_date: string;
  narration: string;
  ledger: string;
  amount: number;
}

interface VatReport {
  client_id: string;
  from_date: string;
  to_date: string;
  output_vat: number;
  input_vat: number;
  net_vat_payable: number;
  output_entries: VatEntry[];
  input_entries: VatEntry[];
  voucher_count: number;
}

function EntryTable({ entries, label, color }: { entries: VatEntry[]; label: string; color: string }) {
  if (!entries.length) return null;
  return (
    <div className={finance.panel}>
      <div className={finance.panelHeader}>
        <h2 className={finance.panelTitle}>{label}</h2>
        <span style={{ marginLeft: "8px", fontSize: "12px", color: "#5a6b89" }}>{entries.length} lines</span>
      </div>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className={finance.table}>
        <thead>
          <tr style={{ borderBottom: "1px solid #e3e8f2" }}>
            {["Date", "Type", "Narration", "Ledger", "Amount"].map(h => (
              <th key={h} style={{ padding: "8px 16px", textAlign: h === "Amount" ? "right" : "left", fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {entries.map((e, i) => (
            <tr key={i} style={{ borderBottom: "1px solid #f5f5f5" }}>
              <td style={{ padding: "8px 16px", fontSize: "12px", color: "#525252", fontFamily: "monospace" }}>{e.voucher_date}</td>
              <td style={{ padding: "8px 16px", fontSize: "12px", color: "#525252" }}>{e.voucher_type}</td>
              <td style={{ padding: "8px 16px", fontSize: "12px", color: "#192952", maxWidth: "280px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{e.narration}</td>
              <td style={{ padding: "8px 16px", fontSize: "12px", color: "#525252" }}>{e.ledger}</td>
              <td style={{ padding: "8px 16px", fontSize: "13px", fontWeight: 600, color, textAlign: "right" }}>{fmt(e.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}

export default function VatWorkingsPage() {
  const startRequest = useReportRequest();
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<VatReport | null>(null);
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

  async function fetchReport() {
    if (!clientId) return;
    if (loading || !fromDate || !toDate || fromDate > toDate) return;
    const signal = startRequest();
    setReport(null);
    setLoading(true); setError(null);
    try {
      const p = new URLSearchParams({ client_id: clientId, from_date: fromDate, to_date: toDate });
      setReport(await api.get(`/api/v1/reports/vat?${p}`, signal));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load VAT workings");
    } finally {
      setLoading(false);
    }
  }




  return (
    <div className={finance.page}>
      <Topbar
        title="VAT Computation"
        subtitle="Live Tally voucher ledger entries · Output and input VAT"
        actions={
          <button disabled={loading || !clientId || !fromDate || !toDate || fromDate > toDate} onClick={fetchReport} style={{ display: "flex", alignItems: "center", gap: "6px", height: "32px", padding: "0 14px", background: "#2f52c4", color: "#fff", border: "none", borderRadius: "8px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>
            <RefreshCw size={12} /> Read Tally
          </button>
        }
      />

      <div className={finance.workspace}>
        {/* Filters */}
        <div className={finance.filters}>
          {[
            { label: "Client", node: <select value={clientId} disabled={loading} onChange={e => {setReport(null); setClientId(rememberCompany(e.target.value));}}>{clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select> },
            { label: "From", node: <input type="date" value={fromDate} disabled={loading} onChange={e => {setReport(null); setFromDate(e.target.value);}} /> },
            { label: "To", node: <input type="date" value={toDate} disabled={loading} onChange={e => {setReport(null); setToDate(e.target.value);}} /> },
          ].map(({ label, node }) => (
            <div key={label} style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
              <label className={finance.fieldLabel}>{label}</label>
              {node}
            </div>
          ))}
          <button disabled={loading || !clientId || !fromDate || !toDate || fromDate > toDate} onClick={fetchReport} style={{ height: "34px", padding: "0 16px", background: "#2f52c4", color: "#fff", border: "none", borderRadius: "7px", fontSize: "13px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>Load</button>
        </div>

        {error && <div style={{ padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px", fontSize: "13px", color: "#dc2626" }}>{error}</div>}
        {loading && <div style={{ padding: "24px", textAlign: "center", color: "#5a6b89", fontSize: "13px" }}>Loading…</div>}

        {report && !loading && (
          <>
            {/* Summary boxes */}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 220px), 1fr))", gap: "12px" }}>
              {[
                { label: "Output VAT (collected)", value: report.output_vat, color: "#0ea5e9", bg: "#f0f9ff" },
                { label: "Input VAT (recoverable)", value: report.input_vat, color: "#059669", bg: "#f0fdf4" },
                { label: "Net VAT payable", value: report.net_vat_payable, color: report.net_vat_payable >= 0 ? "#dc2626" : "#059669", bg: report.net_vat_payable >= 0 ? "#fef2f2" : "#f0fdf4" },
              ].map(({ label, value, color, bg }) => (
                <div key={label} style={{ background: bg, border: `1px solid ${color}30`, borderTop: "var(--metric-edge)", borderRadius: "12px", padding: "18px 20px" }}>
                  <div style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: "8px" }}>{label}</div>
                  <div style={{ fontSize: "22px", fontWeight: 700, color }}>AED {fmt(Math.abs(value))}</div>
                  <div style={{ fontSize: "11px", color: "#5a6b89", marginTop: "4px" }}>{report.from_date} – {report.to_date}</div>
                </div>
              ))}
            </div>

            <div style={{ fontSize: "12px", color: "#5a6b89" }}>
              {report.voucher_count} voucher{report.voucher_count !== 1 ? "s" : ""} in period · only approved and synced vouchers are included
            </div>

            <EntryTable entries={report.output_entries} label="Output VAT lines" color="#0ea5e9" />
            <EntryTable entries={report.input_entries} label="Input VAT lines" color="#059669" />
          </>
        )}
      </div>
    </div>
  );
}
