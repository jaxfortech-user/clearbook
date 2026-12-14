"use client";

import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch } from "@/lib/report-utils";
import { AlertCircle, RefreshCw } from "lucide-react";

interface Vat201Report {
  client_id: string;
  from_date: string;
  to_date: string;
  period: string;
  boxes: Record<string, number | null>;
  labels: Record<string, string>;
  source: string;
  ready_for_ca_review: boolean;
  blocking_issues: string[];
  source_vouchers: Array<{
    voucher_id: string;
    tally_voucher_id?: string | null;
    voucher_type: string;
    voucher_number?: string | null;
    date?: string | null;
    party?: string | null;
    amount: number;
    tax_amount: number;
    document_id?: string | null;
    document_name?: string | null;
    tally_verified_at?: string | null;
  }>;
}

const BOX_ORDER: {box:string;section:string;total?:boolean;highlight?:boolean}[] = [
  ...["Abu Dhabi","Dubai","Sharjah","Ajman","Umm Al Quwain","Ras Al Khaimah","Fujairah"].flatMap(name=>[{box:`1_${name}_amount`,section:"Output"},{box:`1_${name}_vat`,section:"Output"}]),
  ...[1,2,3,4,5,6,7].flatMap(n=>[{box:`${n}_amount`,section:"Output"},...([4,5].includes(n)?[]:[{box:`${n}_vat`,section:"Output"}])]),
  {box:"8",section:"Output",total:true},
  ...[9,10].flatMap(n=>[{box:`${n}_amount`,section:"Input"},{box:`${n}_vat`,section:"Input"}]),
  {box:"11",section:"Input",total:true},{box:"12",section:"Net",total:true},
  {box:"13",section:"Net",total:true},{box:"14",section:"Net",highlight:true},
];

export default function Vat201Page() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<Vat201Report | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const d = new Date();
    setFromDate(`${d.getFullYear()}-04-01`);
    setToDate(d.toISOString().slice(0, 10));
    getClients().then(c => { setClients(c); if (c.length) setClientId(c[0].id); }).catch(() => {});
  }, []);

  const fetchReport = async () => {
    if (!clientId) return;
    setLoading(true);
    setError(null);
    setReport(null);
    try {
      setReport(await reportFetch(`/api/v1/reports/vat201?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`));
    } catch (e: unknown) {
      setReport(null);
      setError(e instanceof Error ? e.message : "Failed to load report");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { if (clientId) fetchReport(); }, [clientId]);

  const inputStyle = {
    height: "34px", padding: "0 10px", borderRadius: "7px",
    border: "1px solid #e0e0e0", fontSize: "13px", color: "#192952",
    background: "#fff", outline: "none", fontFamily: "var(--font-family-sans)",
  };

  const sectionColor: Record<string, string> = {
    Output: "#2f52c4",
    Input: "#059669",
    Net: "#b45309",
  };
  const setupMissing = report?.blocking_issues.some(issue => issue.startsWith("Prepare the complete return")) ?? false;

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar
        title="VAT Form 201"
        subtitle="Live Tally values · Clearbook stores reviewed box classifications"
        actions={
          <button onClick={fetchReport} style={{ display: "flex", alignItems: "center", gap: "6px", height: "32px", padding: "0 14px", background: "#2f52c4", color: "#fff", border: "none", borderRadius: "8px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>
            <RefreshCw size={12} /> Refresh
          </button>
        }
      />

      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: "16px" }}>
        {/* Controls */}
        <div style={{ background: "#fff", border: "1px solid #e3e8f2", borderRadius: "12px", padding: "16px 20px", display: "flex", alignItems: "flex-end", gap: "12px", flexWrap: "wrap" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            <label style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Client</label>
            <select value={clientId} onChange={e => setClientId(e.target.value)} style={{ ...inputStyle, minWidth: "200px" }}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            <label style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>From</label>
            <input type="date" value={fromDate} onChange={e => setFromDate(e.target.value)} style={inputStyle} />
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            <label style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>To</label>
            <input type="date" value={toDate} onChange={e => setToDate(e.target.value)} style={inputStyle} />
          </div>
          <button onClick={fetchReport} style={{ height: "34px", padding: "0 16px", background: "#2f52c4", color: "#fff", border: "none", borderRadius: "7px", fontSize: "13px", fontWeight: 600, cursor: "pointer" }}>
            Load
          </button>
        </div>

        {loading && (
          <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", justifyContent: "center", padding: "60px 0", gap: "10px" }}>
            <div style={{ width: "18px", height: "18px", border: "2px solid #e3e8f2", borderTopColor: "#2f52c4", borderRadius: "50%", animation: "spin 0.7s linear infinite" }} />
            <span style={{ fontSize: "13px", color: "#5a6b89" }}>Computing Form 201…</span>
          </div>
        )}

        {!loading && error && (
          <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{error}</span>
          </div>
        )}

        {!loading && report && (
          <div style={{ background: "#fff", border: "1px solid #e3e8f2", borderRadius: "12px", overflow: "hidden" }}>
            <div style={{ padding: "16px 20px", background: setupMissing ? "#fff7ed" : "#fffbeb", borderBottom: "1px solid #fde68a", color: "#7c2d12", fontSize: "13px", lineHeight: 1.55 }}>
              <strong style={{ display: "block", fontSize: "15px", marginBottom: "4px" }}>
                {setupMissing ? "This VAT return has not been set up yet" : report.ready_for_ca_review ? "Draft ready for CA review" : "This draft still needs review"}
              </strong>
              {setupMissing ? (
                <>
                  <div>No VAT figures have been calculated for this period yet. This is a setup issue, not a zero VAT result.</div>
                  <div style={{ marginTop: "8px" }}><strong>Next step:</strong> Open this client’s <strong>Periods</strong> tab, set up the VAT return for these dates, and complete its ledger classifications. Then come back and select <strong>Load</strong>.</div>
                </>
              ) : (
                <>
                  <div>{report.source}. This is a working draft, not an FTA submission.</div>
                  {report.blocking_issues.map(issue => <div key={issue} style={{ marginTop: "4px" }}>Still to resolve: {issue}</div>)}
                  <div style={{ marginTop: "4px" }}>Reconcile the figures with Tally VAT ledgers and supporting documents before approval.</div>
                </>
              )}
            </div>
            {/* Header */}
            <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "16px 20px", borderBottom: "1px solid #e3e8f2", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <div>
                <span style={{ fontSize: "14px", fontWeight: 700, color: "#192952" }}>UAE VAT Return — Form 201</span>
                <span style={{ marginLeft: "12px", fontSize: "12px", color: "#5a6b89" }}>{report.period}</span>
              </div>
              <div style={{ fontSize: "12px", color: "#5a6b89" }}>
                Amounts in AED &nbsp;·&nbsp; {report.from_date} to {report.to_date}
              </div>
            </div>

            {setupMissing ? (
              <div style={{ padding: "24px 20px", color: "#737373", fontSize: "13px", lineHeight: 1.6 }}>
                <strong style={{ display: "block", color: "#404040", marginBottom: "4px" }}>Form 201 boxes are waiting for setup</strong>
                The box amounts and source transactions will appear here after the return period and classifications are prepared in the client’s Periods tab.
              </div>
            ) : <>
            {/* Table */}
            <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table style={{ width: "100%", borderCollapse: "collapse" }}>
              <thead>
                <tr style={{ background: "#f3f5fa", borderBottom: "1px solid #e3e8f2" }}>
                  <th style={{ padding: "9px 20px", textAlign: "left", fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em", width: "60px" }}>Box</th>
                  <th style={{ padding: "9px 16px", textAlign: "left", fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Description</th>
                  <th style={{ padding: "9px 20px", textAlign: "right", fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em", width: "160px" }}>Amount (AED)</th>
                </tr>
              </thead>
              <tbody>
                {BOX_ORDER.map(({ box, section, total, highlight }) => {
                  const val = report.boxes[box];
                  const label = report.labels[box] ?? `Box ${box}`;
                  const color = sectionColor[section];
                  return (
                    <tr key={box} style={{
                      borderBottom: "1px solid #f5f5f5",
                      background: highlight ? "#fef9ec" : total ? "#f3f5fa" : "transparent",
                    }}
                      onMouseEnter={e => { if (!highlight) e.currentTarget.style.background = "#f9fafb"; }}
                      onMouseLeave={e => { e.currentTarget.style.background = highlight ? "#fef9ec" : total ? "#f3f5fa" : "transparent"; }}>
                      <td style={{ padding: "9px 20px" }}>
                        <span style={{ display: "inline-block", padding: "2px 7px", borderRadius: "4px", fontSize: "11px", fontWeight: 700, background: `${color}18`, color }}>
                          {box}
                        </span>
                      </td>
                      <td style={{ padding: "9px 16px", fontSize: "13px", color: total || highlight ? "#192952" : "#525252", fontWeight: total || highlight ? 600 : 400 }}>
                        {label}
                      </td>
                      <td style={{ padding: "9px 20px", textAlign: "right", fontSize: "13px", fontFamily: "monospace", fontWeight: highlight ? 700 : total ? 600 : 400, color: val == null ? "#b45309" : highlight ? (val >= 0 ? "#b45309" : "#059669") : val === 0 ? "#c0c0c0" : "#192952" }}>
                        {val == null ? "Not calculated" : val === 0 ? "—" : fmt(val)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table></div>

            <div style={{ padding: "14px 20px", borderTop: "1px solid #e3e8f2" }}>
              <div style={{ fontSize: "12px", fontWeight: 700, marginBottom: "8px" }}>Source vouchers and documents ({report.source_vouchers.length})</div>
              <div style={{ maxHeight: "260px", overflow: "auto" }}>
                <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead><tr style={{ textAlign: "left", color: "#737373", fontSize: "11px" }}><th>Date</th><th>Type / reference</th><th>Party</th><th>Source document</th><th style={{ textAlign: "right" }}>Amount</th><th>Read-back</th></tr></thead>
                  <tbody>{report.source_vouchers.map(v => <tr key={v.voucher_id} style={{ borderTop: "1px solid #f0f0f0", fontSize: "12px" }}>
                    <td style={{ padding: "7px 4px" }}>{v.date ?? "—"}</td>
                    <td style={{ padding: "7px 4px" }}>{v.voucher_type} · {v.voucher_number || v.tally_voucher_id || v.voucher_id.slice(0, 8)}</td>
                    <td style={{ padding: "7px 4px" }}>{v.party || "—"}</td>
                    <td style={{ padding: "7px 4px" }}>{v.document_id ? <a href={`/documents/${v.document_id}`} style={{ color: "#2f52c4", textDecoration: "underline" }}>{v.document_name || "Open source document"}</a> : "No source document linked"}</td>
                    <td style={{ padding: "7px 4px", textAlign: "right", fontFamily: "monospace" }}>{fmt(v.amount)}</td>
                    <td style={{ padding: "7px 4px", color: v.tally_verified_at ? "#047857" : "#b91c1c" }}>{v.tally_verified_at ? "Verified" : "Unverified"}</td>
                  </tr>)}</tbody>
                </table></div>
                {!report.source_vouchers.length && <div style={{ padding: "10px 0", color: "#737373", fontSize: "12px" }}>No posted vouchers were found for this period.</div>}
              </div>
            </div>

            {/* Net payable highlight */}
            <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "16px 20px", background: report.boxes["14"] == null ? "#fffbeb" : report.boxes["14"] >= 0 ? "#fef9ec" : "#f0fdf4", borderTop: "2px solid #e3e8f2", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span style={{ fontSize: "14px", fontWeight: 700, color: "#192952" }}>
                Net VAT {report.boxes["14"] == null ? "position" : report.boxes["14"] >= 0 ? "Payable" : "Refundable"} to FTA
              </span>
              <span style={{ fontSize: "20px", fontWeight: 700, fontFamily: "monospace", color: (report.boxes["14"] ?? 0) >= 0 ? "#b45309" : "#059669" }}>
                {report.boxes["14"] == null ? "Not calculated" : `AED ${fmt(Math.abs(report.boxes["14"]))}`}
              </span>
            </div>
            </>}
          </div>
        )}
      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
