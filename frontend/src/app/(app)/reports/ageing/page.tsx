"use client";

import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { api, getClients, type Client } from "@/lib/api";
import { AlertCircle, RefreshCw } from "lucide-react";

function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

interface AgeingRow {
  party: string;
  outstanding: number;
  bucket: string;
  days: number;
  oldest_invoice_date: string;
}

interface AgeingLedger {
  rows: AgeingRow[];
  totals: Record<string, number>;
  grand_total: number;
}

interface AgeingReport {
  client_id: string;
  as_of_date: string;
  source: string;
  ar: AgeingLedger;
  ap: AgeingLedger;
}

const BUCKETS = ["0-30", "31-60", "61-90", "90+"];
const BUCKET_COLORS: Record<string, string> = {
  "0-30": "#059669",
  "31-60": "#b45309",
  "61-90": "#dc2626",
  "90+": "#7f1d1d",
};

function AgeingTable({ title, data, color }: { title: string; data: AgeingLedger; color: string }) {
  if (!data.rows.length) {
    return (
      <div style={{ background: "#fff", border: "1px solid #e3e8f2", borderRadius: "12px", overflow: "hidden" }}>
        <div style={{ padding: "12px 20px", borderBottom: "1px solid #e3e8f2", background: "#f3f5fa" }}>
          <span style={{ fontSize: "13px", fontWeight: 600, color }}>{title}</span>
        </div>
        <div style={{ padding: "24px 20px", fontSize: "13px", color: "#5a6b89", textAlign: "center" as const }}>No outstanding balances</div>
      </div>
    );
  }

  return (
    <div style={{ background: "#fff", border: "1px solid #e3e8f2", borderRadius: "12px", overflow: "hidden" }}>
      {/* Header */}
      <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "12px 20px", borderBottom: "1px solid #e3e8f2", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span style={{ fontSize: "13px", fontWeight: 600, color }}>{title}</span>
        <span style={{ fontSize: "13px", fontWeight: 700, fontFamily: "monospace", color }}>
          Total: AED {fmt(data.grand_total)}
        </span>
      </div>

      {/* Bucket summary */}
      <div style={{ padding: "12px 20px", borderBottom: "1px solid #e3e8f2", display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 180px), 1fr))", gap: "8px" }}>
        {BUCKETS.map(b => (
          <div key={b} style={{ padding: "8px 12px", borderRadius: "8px", background: `${BUCKET_COLORS[b]}12`, border: `1px solid ${BUCKET_COLORS[b]}30` }}>
            <div style={{ fontSize: "11px", fontWeight: 600, color: BUCKET_COLORS[b], marginBottom: "2px" }}>{b} days</div>
            <div style={{ fontSize: "13px", fontWeight: 700, fontFamily: "monospace", color: (data.totals[b] || 0) > 0 ? BUCKET_COLORS[b] : "#c0c0c0" }}>
              {(data.totals[b] || 0) > 0 ? `AED ${fmt(data.totals[b])}` : "—"}
            </div>
          </div>
        ))}
      </div>

      {/* Detail rows */}
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table style={{ width: "100%", borderCollapse: "collapse" }}>
        <thead>
          <tr style={{ background: "#f3f5fa", borderBottom: "1px solid #e3e8f2" }}>
            <th style={{ padding: "8px 20px", textAlign: "left" as const, fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Party</th>
            <th style={{ padding: "8px 16px", textAlign: "right" as const, fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Outstanding (AED)</th>
            <th style={{ padding: "8px 16px", textAlign: "center" as const, fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Bucket</th>
            <th style={{ padding: "8px 16px", textAlign: "right" as const, fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Days</th>
            <th style={{ padding: "8px 20px", textAlign: "left" as const, fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Oldest Invoice</th>
          </tr>
        </thead>
        <tbody>
          {data.rows.map((row, i) => (
            <tr key={i} style={{ borderBottom: "1px solid #f5f5f5" }}
              onMouseEnter={e => (e.currentTarget.style.background = "#f3f5fa")}
              onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
              <td style={{ padding: "9px 20px", fontSize: "13px", color: "#192952" }}>{row.party}</td>
              <td style={{ padding: "9px 16px", textAlign: "right" as const, fontSize: "13px", fontFamily: "monospace", fontWeight: 500, color: row.outstanding < 0 ? "#059669" : "#192952" }}>
                {fmt(row.outstanding)}
              </td>
              <td style={{ padding: "9px 16px", textAlign: "center" as const }}>
                <span style={{ display: "inline-block", padding: "2px 8px", borderRadius: "4px", fontSize: "11px", fontWeight: 700, background: `${BUCKET_COLORS[row.bucket]}18`, color: BUCKET_COLORS[row.bucket] }}>
                  {row.bucket}
                </span>
              </td>
              <td style={{ padding: "9px 16px", textAlign: "right" as const, fontSize: "13px", fontFamily: "monospace", color: BUCKET_COLORS[row.bucket] }}>{row.days}</td>
              <td style={{ padding: "9px 20px", fontSize: "12px", color: "#5a6b89" }}>{row.oldest_invoice_date}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}

export default function AgeingPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [asOfDate, setAsOfDate] = useState("");
  const [report, setReport] = useState<AgeingReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [clientsError, setClientsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<"ar" | "ap" | "both">("both");
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    setAsOfDate(new Date().toISOString().slice(0, 10));
    let cancelled = false;
    getClients().then(rows => {
      if (cancelled) return;
      setClients(rows);
      setClientId(rows[0]?.id ?? "");
      if (!rows.length) setClientsError("Add a client before generating the ageing report.");
    }).catch(error => {
      if (!cancelled) setClientsError(error instanceof Error ? error.message : "Could not load clients.");
    });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    setReport(null);
    setError(null);
    if (!clientId || !asOfDate) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    const query = new URLSearchParams({ client_id: clientId, as_of_date: asOfDate });
    void api.get<AgeingReport>(`/api/v1/reports/ageing?${query}`).then(result => {
      if (cancelled) return;
      if (result.source !== "tally_live") throw new Error("The ageing report could not confirm a live Tally source.");
      setReport(result);
    }).catch(error => {
      if (!cancelled) setError(error instanceof Error ? error.message : "Could not load the ageing report.");
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; };
  }, [clientId, asOfDate, refreshKey]);

  const inputStyle = {
    height: "34px", padding: "0 10px", borderRadius: "7px",
    border: "1px solid #e0e0e0", fontSize: "13px", color: "#192952",
    background: "#fff", outline: "none", fontFamily: "var(--font-family-sans)",
  };

  const tabStyle = (active: boolean) => ({
    padding: "5px 14px", borderRadius: "6px", fontSize: "12.5px", fontWeight: 600,
    cursor: "pointer" as const, border: "none",
    background: active ? "#2f52c4" : "transparent",
    color: active ? "#fff" : "#525252",
  });

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar
        title="AR / AP Ageing"
        subtitle="Live Tally bill allocations · Outstanding balances by age"
        actions={
          <button onClick={() => setRefreshKey(key => key + 1)} disabled={loading || !clientId || !asOfDate} style={{ display: "flex", alignItems: "center", gap: "6px", height: "32px", padding: "0 14px", background: "#2f52c4", color: "#fff", border: "none", borderRadius: "8px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>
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
            <label style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>As of Date</label>
            <input type="date" value={asOfDate} onChange={e => setAsOfDate(e.target.value)} style={inputStyle} />
          </div>
          <div style={{ flexWrap: "wrap", minWidth: 0,  marginLeft: "auto", display: "flex", gap: "4px", background: "#f5f5f5", borderRadius: "8px", padding: "3px" }}>
            <button onClick={() => setView("both")} style={tabStyle(view === "both")}>Both</button>
            <button onClick={() => setView("ar")} style={tabStyle(view === "ar")}>AR</button>
            <button onClick={() => setView("ap")} style={tabStyle(view === "ap")}>AP</button>
          </div>
        </div>

        {loading && (
          <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", justifyContent: "center", padding: "60px 0", gap: "10px" }}>
            <div style={{ width: "18px", height: "18px", border: "2px solid #e3e8f2", borderTopColor: "#2f52c4", borderRadius: "50%", animation: "spin 0.7s linear infinite" }} />
            <span style={{ fontSize: "13px", color: "#5a6b89" }}>Computing ageing…</span>
          </div>
        )}

        {(clientsError || (!loading && error)) && (
          <div role="alert" style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{clientsError || error}</span>
          </div>
        )}

        {!loading && report?.client_id === clientId && report.as_of_date === asOfDate && (
          <>
            {(view === "ar" || view === "both") && (
              <AgeingTable title="Accounts Receivable (AR) — Debtors" data={report.ar} color="#2f52c4" />
            )}
            {(view === "ap" || view === "both") && (
              <AgeingTable title="Accounts Payable (AP) — Creditors" data={report.ap} color="#dc2626" />
            )}
          </>
        )}
      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
