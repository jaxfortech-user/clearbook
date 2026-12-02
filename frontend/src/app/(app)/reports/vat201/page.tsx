"use client";

import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { AlertCircle, RefreshCw, Download } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

interface Vat201Report {
  client_id: string;
  from_date: string;
  to_date: string;
  period: string;
  boxes: Record<string, number>;
  labels: Record<string, string>;
}

const BOX_ORDER = [
  { box: "1a", section: "Output" },
  { box: "1b", section: "Output" },
  { box: "2a", section: "Output" },
  { box: "2b", section: "Output" },
  { box: "3a", section: "Output" },
  { box: "3b", section: "Output" },
  { box: "4a", section: "Output" },
  { box: "4b", section: "Output" },
  { box: "5",  section: "Output" },
  { box: "6",  section: "Output", total: true },
  { box: "7",  section: "Output", total: true },
  { box: "8",  section: "Input" },
  { box: "9a", section: "Input" },
  { box: "9b", section: "Input" },
  { box: "10a", section: "Input" },
  { box: "10b", section: "Input" },
  { box: "11", section: "Input", total: true },
  { box: "12", section: "Input", total: true },
  { box: "13", section: "Net" },
  { box: "14", section: "Net", highlight: true },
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
    try {
      const token = localStorage.getItem("access_token");
      const res = await fetch(
        `${API}/reports/vat201?client_id=${clientId}&from_date=${fromDate}&to_date=${toDate}`,
        { headers: { Authorization: `Bearer ${token}` } }
      );
      if (!res.ok) throw new Error(await res.text());
      setReport(await res.json());
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load report");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { if (clientId) fetchReport(); }, [clientId]);

  const inputStyle = {
    height: "34px", padding: "0 10px", borderRadius: "7px",
    border: "1px solid #e0e0e0", fontSize: "13px", color: "#0a0a0a",
    background: "#fff", outline: "none", fontFamily: "var(--font-family-sans)",
  };

  const sectionColor: Record<string, string> = {
    Output: "#5266eb",
    Input: "#059669",
    Net: "#b45309",
  };

  return (
    <div style={{ minHeight: "100vh", background: "#fafafa" }}>
      <Topbar
        title="VAT Form 201"
        subtitle="UAE FTA Return — mapped boxes"
        actions={
          <button onClick={fetchReport} style={{ display: "flex", alignItems: "center", gap: "6px", height: "32px", padding: "0 14px", background: "#5266eb", color: "#fff", border: "none", borderRadius: "8px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>
            <RefreshCw size={12} /> Refresh
          </button>
        }
      />

      <div style={{ padding: "24px 28px", display: "flex", flexDirection: "column", gap: "16px" }}>
        {/* Controls */}
        <div style={{ background: "#fff", border: "1px solid #ebebeb", borderRadius: "12px", padding: "16px 20px", display: "flex", alignItems: "flex-end", gap: "12px", flexWrap: "wrap" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            <label style={{ fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Client</label>
            <select value={clientId} onChange={e => setClientId(e.target.value)} style={{ ...inputStyle, minWidth: "200px" }}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            <label style={{ fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>From</label>
            <input type="date" value={fromDate} onChange={e => setFromDate(e.target.value)} style={inputStyle} />
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            <label style={{ fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>To</label>
            <input type="date" value={toDate} onChange={e => setToDate(e.target.value)} style={inputStyle} />
          </div>
          <button onClick={fetchReport} style={{ height: "34px", padding: "0 16px", background: "#5266eb", color: "#fff", border: "none", borderRadius: "7px", fontSize: "13px", fontWeight: 600, cursor: "pointer" }}>
            Load
          </button>
        </div>

        {loading && (
          <div style={{ display: "flex", alignItems: "center", justifyContent: "center", padding: "60px 0", gap: "10px" }}>
            <div style={{ width: "18px", height: "18px", border: "2px solid #ebebeb", borderTopColor: "#5266eb", borderRadius: "50%", animation: "spin 0.7s linear infinite" }} />
            <span style={{ fontSize: "13px", color: "#a3a3a3" }}>Computing Form 201…</span>
          </div>
        )}

        {!loading && error && (
          <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{error}</span>
          </div>
        )}

        {!loading && report && (
          <div style={{ background: "#fff", border: "1px solid #ebebeb", borderRadius: "12px", overflow: "hidden" }}>
            {/* Header */}
            <div style={{ padding: "16px 20px", borderBottom: "1px solid #ebebeb", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <div>
                <span style={{ fontSize: "14px", fontWeight: 700, color: "#0a0a0a" }}>UAE VAT Return — Form 201</span>
                <span style={{ marginLeft: "12px", fontSize: "12px", color: "#a3a3a3" }}>{report.period}</span>
              </div>
              <div style={{ fontSize: "12px", color: "#a3a3a3" }}>
                Amounts in AED &nbsp;·&nbsp; {report.from_date} to {report.to_date}
              </div>
            </div>

            {/* Table */}
            <table style={{ width: "100%", borderCollapse: "collapse" }}>
              <thead>
                <tr style={{ background: "#fafafa", borderBottom: "1px solid #ebebeb" }}>
                  <th style={{ padding: "9px 20px", textAlign: "left", fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.05em", width: "60px" }}>Box</th>
                  <th style={{ padding: "9px 16px", textAlign: "left", fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Description</th>
                  <th style={{ padding: "9px 20px", textAlign: "right", fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.05em", width: "160px" }}>Amount (AED)</th>
                </tr>
              </thead>
              <tbody>
                {BOX_ORDER.map(({ box, section, total, highlight }) => {
                  const val = report.boxes[box] ?? 0;
                  const label = report.labels[box] ?? `Box ${box}`;
                  const color = sectionColor[section];
                  return (
                    <tr key={box} style={{
                      borderBottom: "1px solid #f5f5f5",
                      background: highlight ? "#fef9ec" : total ? "#fafafa" : "transparent",
                    }}
                      onMouseEnter={e => { if (!highlight) e.currentTarget.style.background = "#f9fafb"; }}
                      onMouseLeave={e => { e.currentTarget.style.background = highlight ? "#fef9ec" : total ? "#fafafa" : "transparent"; }}>
                      <td style={{ padding: "9px 20px" }}>
                        <span style={{ display: "inline-block", padding: "2px 7px", borderRadius: "4px", fontSize: "11px", fontWeight: 700, background: `${color}18`, color }}>
                          {box}
                        </span>
                      </td>
                      <td style={{ padding: "9px 16px", fontSize: "13px", color: total || highlight ? "#0a0a0a" : "#525252", fontWeight: total || highlight ? 600 : 400 }}>
                        {label}
                      </td>
                      <td style={{ padding: "9px 20px", textAlign: "right", fontSize: "13px", fontFamily: "monospace", fontWeight: highlight ? 700 : total ? 600 : 400, color: highlight ? (val >= 0 ? "#b45309" : "#059669") : val === 0 ? "#c0c0c0" : "#0a0a0a" }}>
                        {val === 0 ? "—" : fmt(val)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>

            {/* Net payable highlight */}
            <div style={{ padding: "16px 20px", background: (report.boxes["14"] ?? 0) >= 0 ? "#fef9ec" : "#f0fdf4", borderTop: "2px solid #ebebeb", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span style={{ fontSize: "14px", fontWeight: 700, color: "#0a0a0a" }}>
                Net VAT {(report.boxes["14"] ?? 0) >= 0 ? "Payable" : "Refundable"} to FTA
              </span>
              <span style={{ fontSize: "20px", fontWeight: 700, fontFamily: "monospace", color: (report.boxes["14"] ?? 0) >= 0 ? "#b45309" : "#059669" }}>
                AED {fmt(Math.abs(report.boxes["14"] ?? 0))}
              </span>
            </div>
          </div>
        )}
      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
