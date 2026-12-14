"use client";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";
import { fmt, reportFetch, COLORS } from "@/lib/report-utils";
import { RefreshCw, AlertCircle } from "lucide-react";

interface LedgerRow { date: string; type: string; ref: string; narration: string; debit: number; credit: number; balance: number; }
interface PartyLedger { party_name: string; from_date: string; to_date: string; rows: LedgerRow[]; closing_balance: number; total_debit: number; total_credit: number; }

export default function PartyLedgerPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [parties, setParties] = useState<string[]>([]);
  const [party, setParty] = useState("");
  const [partyInput, setPartyInput] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [report, setReport] = useState<PartyLedger | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const d = new Date();
    setFromDate(`${d.getFullYear()}-01-01`);
    setToDate(d.toISOString().slice(0, 10));
    getClients().then(c => { setClients(c); if (c.length) setClientId(c[0].id); }).catch(() => {});
  }, []);

  useEffect(() => {
    if (!clientId) return;
    reportFetch<{ parties: string[] }>(`/api/v1/reports/parties?client_id=${clientId}`)
      .then(r => setParties(r.parties)).catch(() => {});
  }, [clientId]);

  const load = async () => {
    if (!clientId || !partyInput.trim()) return;
    setLoading(true); setError(null);
    try {
      setReport(await reportFetch(`/api/v1/reports/party-ledger?client_id=${clientId}&party_name=${encodeURIComponent(partyInput)}&from_date=${fromDate}&to_date=${toDate}`));
    } catch (e: unknown) { setError(e instanceof Error ? e.message : "Error"); }
    finally { setLoading(false); }
  };

  const inp = { height: 34, padding: "0 10px", borderRadius: 7, border: `1px solid ${COLORS.border}`, fontSize: 13, background: "#fff", outline: "none" } as const;
  const isCredit = (report?.closing_balance ?? 0) < 0;

  return (
    <div style={{ minHeight: "100vh", background: COLORS.bg }}>
      <Topbar title="Party Ledger" subtitle="Live Tally data · Statement of account per party"
        actions={<button onClick={load} style={{ display: "flex", alignItems: "center", gap: 6, height: 32, padding: "0 14px", background: COLORS.primary, color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}><RefreshCw size={12} /> Load</button>} />
      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: 16 }}>
        <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, padding: "16px 20px", display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" as const }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <label style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Client</label>
            <select value={clientId} onChange={e => setClientId(e.target.value)} style={{ ...inp, minWidth: 180 }}>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4, flex: 1, minWidth: 220 }}>
            <label style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>Party Name</label>
            <input list="party-list" value={partyInput} onChange={e => setPartyInput(e.target.value)}
              placeholder="Type or select party…" style={{ ...inp, width: "100%" }} />
            <datalist id="party-list">{parties.map(p => <option key={p} value={p} />)}</datalist>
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
            {[
              { label: "Total Debit", value: report.total_debit, color: COLORS.red },
              { label: "Total Credit", value: report.total_credit, color: COLORS.green },
              { label: "Closing Balance", value: Math.abs(report.closing_balance), color: isCredit ? COLORS.green : COLORS.primary },
            ].map(({ label, value, color }) => (
              <div key={label} style={{ flex: "1 1 180px", padding: "18px 20px", background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12 }}>
                <div style={{ fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.06em", marginBottom: 8 }}>{label}</div>
                <div style={{ fontSize: 22, fontWeight: 700, fontFamily: "monospace", color }}>AED {fmt(value)}</div>
                {label === "Closing Balance" && <div style={{ fontSize: 11, color, marginTop: 4 }}>{isCredit ? "Credit (you owe)" : "Debit (owed to you)"}</div>}
              </div>
            ))}
          </div>
        )}

        {loading && <div style={{ flexWrap: "wrap",  display: "flex", justifyContent: "center", padding: "60px 0", gap: 10 }}><div style={{ width: 18, height: 18, border: "2px solid #e3e8f2", borderTopColor: COLORS.primary, borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /><span style={{ fontSize: 13, color: COLORS.muted }}>Loading ledger…</span></div>}
        {!loading && error && <div style={{ flexWrap: "wrap",  display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8 }}><AlertCircle size={14} color="#dc2626" /><span style={{ fontSize: 13, color: "#dc2626" }}>{error}</span></div>}

        {!loading && !report && !error && (
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10, padding: "60px 0" }}>
            <span style={{ fontSize: 13, color: COLORS.muted }}>Select a client and party name, then click Load</span>
          </div>
        )}

        {!loading && report && (
          <div style={{ background: COLORS.card, border: `1px solid ${COLORS.border}`, borderRadius: 12, overflow: "hidden" }}>
            <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "12px 20px", borderBottom: `1px solid ${COLORS.border}`, display: "flex", justifyContent: "space-between" }}>
              <span style={{ fontSize: 13, fontWeight: 600 }}>Statement: {report.party_name}</span>
              <span style={{ fontSize: 12, color: COLORS.muted }}>{report.from_date} to {report.to_date}</span>
            </div>
            <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table style={{ width: "100%", borderCollapse: "collapse" }}>
              <thead>
                <tr style={{ background: COLORS.bg, borderBottom: `1px solid ${COLORS.border}` }}>
                  {["Date", "Type", "Reference", "Narration", "Debit (AED)", "Credit (AED)", "Balance (AED)"].map((h, i) => (
                    <th key={h} style={{ padding: "9px 16px", textAlign: i > 3 ? "right" as const : "left" as const, fontSize: 11, fontWeight: 600, color: COLORS.muted, textTransform: "uppercase" as const, letterSpacing: "0.05em" }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {report.rows.map((r, i) => (
                  <tr key={i} style={{ borderBottom: `1px solid ${COLORS.subtle}` }}
                    onMouseEnter={e => (e.currentTarget.style.background = COLORS.subtle)}
                    onMouseLeave={e => (e.currentTarget.style.background = "transparent")}>
                    <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.muted, whiteSpace: "nowrap" as const }}>{r.date}</td>
                    <td style={{ padding: "9px 16px", fontSize: 12 }}>{r.type.replace(/_/g, " ")}</td>
                    <td style={{ padding: "9px 16px", fontSize: 12, fontFamily: "monospace", color: COLORS.primary }}>{r.ref}</td>
                    <td style={{ padding: "9px 16px", fontSize: 12, color: COLORS.muted, maxWidth: 220, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" as const }}>{r.narration}</td>
                    <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, color: r.debit > 0 ? COLORS.red : COLORS.muted }}>{r.debit > 0 ? fmt(r.debit) : "—"}</td>
                    <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, color: r.credit > 0 ? COLORS.green : COLORS.muted }}>{r.credit > 0 ? fmt(r.credit) : "—"}</td>
                    <td style={{ padding: "9px 16px", textAlign: "right" as const, fontFamily: "monospace", fontSize: 13, fontWeight: 600, color: r.balance >= 0 ? COLORS.primary : COLORS.green }}>{fmt(Math.abs(r.balance))} {r.balance < 0 ? "Cr" : "Dr"}</td>
                  </tr>
                ))}
                {report.rows.length === 0 && <tr><td colSpan={7} style={{ padding: "40px", textAlign: "center" as const, color: COLORS.muted }}>No transactions found</td></tr>}
              </tbody>
              <tfoot>
                <tr style={{ background: "#f0f4ff", borderTop: `2px solid ${COLORS.border}` }}>
                  <td colSpan={4} style={{ padding: "11px 16px", fontWeight: 700, fontSize: 13 }}>Closing Balance</td>
                  <td style={{ padding: "11px 16px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, color: COLORS.red }}>{fmt(report.total_debit)}</td>
                  <td style={{ padding: "11px 16px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, color: COLORS.green }}>{fmt(report.total_credit)}</td>
                  <td style={{ padding: "11px 16px", textAlign: "right" as const, fontFamily: "monospace", fontWeight: 700, color: isCredit ? COLORS.green : COLORS.primary }}>{fmt(Math.abs(report.closing_balance))} {isCredit ? "Cr" : "Dr"}</td>
                </tr>
              </tfoot>
            </table></div>
          </div>
        )}
      </div>
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
