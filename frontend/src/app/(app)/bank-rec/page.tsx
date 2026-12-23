"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { statementHistory } from "@/lib/statement-history";
import { TallyPanel } from "@/components/tally-view";
import { Button } from "@/components/ui/button";
import { BankRun } from "@/components/bank-run";
import { BankOutstandingReview } from "@/components/bank-outstanding-review";

import { useEffect, useRef, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import finance from "@/components/finance-report.module.css";
import { api, getClients, uploadBankStatement, matchTransaction, unmatchTransaction, updateReconciliation, getReconciliationsByClient, getReconciliation, deleteReconciliation, refreshReconciliationMatches, type Client, type Reconciliation, type BankTransaction } from "@/lib/api";
import { Upload, CheckCircle, AlertCircle, Link2, Trash2, RefreshCw } from "lucide-react";

function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function StatusPill({ matched }: { matched: boolean }) {
  return (
    <span style={{
      display: "inline-flex", alignItems: "center", gap: "4px",
      padding: "2px 8px", borderRadius: "9999px", fontSize: "11px", fontWeight: 600,
      background: matched ? "#d1fae5" : "#fef3c7",
      color: matched ? "#059669" : "#b45309",
    }}>
      <span style={{ width: "5px", height: "5px", borderRadius: "50%", background: "currentColor" }} />
      {matched ? "Matched" : "Unmatched"}
    </span>
  );
}

export default function BankRecPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [statement, setRec] = useState<Reconciliation | null>(null);
  const [period, setPeriod] = useState<{from: string; to: string} | null>(null);
  const historyRequest = useRef(0);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [matchingId, setMatchingId] = useState<string | null>(null);
  const [matchReason,setMatchReason]=useState<Record<string,string>>({});
  const [matchError, setMatchError] = useState<string | null>(null);
  const [matchInput, setMatchInput] = useState<Record<string, string>>({});
  const fileRef = useRef<HTMLInputElement>(null);
  const [bankAccounts,setBankAccounts]=useState<string[]>([]);
  const [bankLedger,setBankLedger]=useState("");
  const [history, setHistory] = useState<Array<{ id: string; period_start: string; period_end: string; bank_account: string; status: string }>>([]);

  const visibleHistory = statementHistory(history, bankLedger, period);
  const selected = visibleHistory.find(row => row.id === statement?.id);
  const rec = selected && statement?.client_id === clientId ? statement : null;

  async function refreshHistory(id: string) {
    const request = ++historyRequest.current;
    const rows = await getReconciliationsByClient(id);
    if (request === historyRequest.current) setHistory(rows.filter(row => row.status !== "archived"));
  }

  const canDeleteRec = !!rec && !["completed", "archived"].includes(rec.status) && rec.transactions.every(transaction => !transaction.matched && !transaction.suggested_voucher_id);

  const handleDeleteReconciliation = async () => {
    if (!rec || !canDeleteRec) return;
    const period = history.find(row => row.id === rec.id);
    const confirmed = window.confirm(
      `Delete the unfinished statement "${rec.filename}"${period ? ` for ${period.period_start} to ${period.period_end}` : ""}? This permanently removes its imported statement lines and matches from Jaxfor Finance. It does not change Tally vouchers or the source PDF.`
    );
    if (!confirmed) return;
    setUploading(true);
    setUploadError(null);
    try {
      await deleteReconciliation(rec.id);
      setRec(null);
      setUploadError(null);
      setHistory(rows => rows.filter(row => row.id !== rec.id));
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : "Could not delete this reconciliation");
    } finally {
      setUploading(false);
    }
  };

  useEffect(() => {
    let active = true;
    if (clientId) refreshHistory(clientId).catch(e => { if (active) setUploadError(e.message); });
    return () => { active = false; };
  }, [clientId]);

  useEffect(() => {
    getClients().then(c => { setClients(c); if (c.length) setClientId(chosenCompany(c, c[0].id)); }).catch(() => {});
  }, []);

  const handleUpload = async (file: File) => {
    if (!clientId) { setUploadError("Select a client first"); return; }
    setUploading(true);
    setUploadError(null);
    try {
      setRec(null);
      const result = await uploadBankStatement(clientId, file, bankLedger);
      if (result.client_id !== clientId || result.filename !== file.name) {
        throw new Error("The returned statement did not match this file and client. Check statement history before retrying.");
      }
      try {
        await refreshHistory(clientId);
      } catch {
        setUploadError(file.name + " uploaded. Reload statement history before continuing.");
        return;
      }
      setRec(result);
    } catch (e: unknown) {
      setUploadError(file.name + " — " + (e instanceof Error ? e.message : "Upload failed"));
      await refreshHistory(clientId).catch(() => {});
    } finally {
      setUploading(false);
    }
  };

  const handleMatch = async (txn: BankTransaction) => {
    if (!rec) return;
    const ref = matchInput[txn.id] ?? txn.suggested_voucher_id ?? "";
    if (!ref.trim()) return;
    setMatchError(null);
    try {
      const updated = await matchTransaction(rec.id, txn.id, ref.trim(),matchReason[txn.id]);
      setRec(updated);
      setMatchingId(null);
    } catch (e) { setMatchError(e instanceof Error ? e.message : "Match could not be saved"); }
  };

  const handleRefreshMatches = async () => {
    if (!rec) return;
    setUploading(true);
    setUploadError(null);
    try { setRec(await refreshReconciliationMatches(rec.id)); }
    catch (error) { setUploadError(error instanceof Error ? error.message : "Could not refresh matches"); }
    finally { setUploading(false); }
  };

  const matched = rec?.transactions.filter(t => t.matched) ?? [];
  const unmatched = rec?.transactions.filter(t => !t.matched) ?? [];


  return (
    <div className={finance.page}>
      <Topbar title="Bank Reconciliation" subtitle="Upload statement · match transactions" />
      <div className={finance.workspace}>
        <div className={finance.notice} role="note">
          Matching here reconciles the statement in Jaxfor Finance. Tally bank clearance dates and native reconciliation require a separate check in Tally. Resolve charges, split settlements and timing differences before completing this reconciliation.
        </div>

        {/* Upload card */}
        <div className={`${finance.filters} ${finance.upload}`}>
          <div style={{ display: "flex", alignItems: "center", gap: "12px", flexWrap: "wrap" }}>
            <div className={`${finance.field} ${finance.companyField}`}>
              <label htmlFor="bank-reconciliation-client">Client</label>
              <select id="bank-reconciliation-client" disabled={uploading} value={clientId} onChange={e => { setRec(null); setPeriod(null); setHistory([]); setUploadError(null); setBankAccounts([]); setBankLedger(""); setClientId(rememberCompany(e.target.value)); }}>
                {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </div>
            {clientId && <div className={finance.field}>
              <label htmlFor="statement-bank-account">Statement bank account</label>
              <button type="button" className={finance.action} disabled={uploading} onClick={async () => {
                setUploading(true);
                setUploadError(null);
                try {
                  const result = await api.get<{accounts:string[]}>(`/api/v1/clients/${clientId}/tally-setup/bank-accounts`);
                  setBankAccounts(result.accounts);
                  if (!result.accounts.length) setUploadError("No Tally bank accounts found.");
                } catch(e) { setUploadError(e instanceof Error ? e.message : "Bank account discovery failed."); }
                finally { setUploading(false); }
              }}>Read bank accounts</button>
              <select id="statement-bank-account" disabled={uploading} value={bankLedger} onChange={event => { setRec(null); setUploadError(null); setBankLedger(event.target.value); }}>
                <option value="">Match the account printed on the statement</option>
                {bankAccounts.map(name => <option key={name} value={name}>{name}</option>)}
              </select>
            </div>}
            <div style={{ marginTop: "auto" }}>
              <input ref={fileRef} type="file" accept=".pdf,.csv,.xlsx,.xls" style={{ display: "none" }}
                onChange={e => { if (e.target.files?.[0]) handleUpload(e.target.files[0]); e.target.value = ""; }}
              />
              <button
                onClick={() => fileRef.current?.click()}
                disabled={uploading || !clientId}
                style={{ display: "flex", alignItems: "center", gap: "6px", height: "34px", padding: "0 16px", background: uploading || !clientId ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "7px", fontSize: "13px", fontWeight: 600, cursor: uploading || !clientId ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)" }}
                onMouseEnter={e => { if (!uploading && clientId) e.currentTarget.style.background = "#2444a8"; }}
                onMouseLeave={e => { if (!uploading && clientId) e.currentTarget.style.background = "#2f52c4"; }}
              >
                {uploading
                  ? <><span style={{ width: "13px", height: "13px", border: "2px solid rgba(255,255,255,0.4)", borderTopColor: "#fff", borderRadius: "50%", animation: "spin 0.7s linear infinite", display: "inline-block" }} /> Uploading…</>
                  : <><Upload size={13} /> Upload Bank Statement</>
                }
              </button>
            </div>
          </div>
        {clientId && <TallyPanel key={clientId} view="bank-statements" client={clientId} onPeriod={next => { setPeriod(next); if (next?.from !== period?.from || next?.to !== period?.to) setRec(null); }}/>}
          <p style={{ fontSize: "12px", color: "#5a6b89", margin: 0 }}>Accepts PDF, CSV, XLSX — AI suggests matches to voucher bank movements. Completion requires verified postings and a balanced reconciliation.</p>
          <div style={{ display: "flex", alignItems: "end", gap: "10px", flexWrap: "wrap" }}>
            {period && <div className={finance.notice} style={{width:"100%"}} role="status">
              {rec ? "Viewing statement" : visibleHistory.length ? "Statements available" : "No saved statement found"} for {period.from} to {period.to}
              {bankLedger && <> · {bankLedger}</>}. {!rec && (visibleHistory.length ? "Choose a statement below." : "Use Upload Bank Statement above.")}
            </div>}
            <label>Open an existing statement <select disabled={uploading} value={rec?.id ?? ""} onChange={async e => {
              const selected = e.target.value;
              if (!selected) { setRec(null); return; }
              setRec(null); setUploading(true); setUploadError(null);
              try { setRec(await getReconciliation(selected)); } catch (error) { setUploadError(error instanceof Error ? error.message : "Could not open statement"); } finally { setUploading(false); }
            }}><option value="">Select a statement</option>{visibleHistory.map(row => <option key={row.id} value={row.id}>{row.bank_account} · {row.period_start} to {row.period_end} · {row.status} · {row.id.slice(0, 8)}</option>)}</select></label>
            {rec && <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <Button type="button" size="sm" disabled={uploading || rec.status !== "in_progress"} onClick={handleRefreshMatches}>
                <RefreshCw size={14} /> Run auto reconciliation
              </Button>
              <Button type="button" variant="danger" size="sm" disabled={uploading || !canDeleteRec} onClick={handleDeleteReconciliation} aria-label={`Delete unfinished statement ${rec.filename}`}>
                <Trash2 size={14} /> Delete this statement
              </Button>
              {!canDeleteRec && <span style={{ color: "#737373", fontSize: 12 }}>Linked vouchers or completed statements must be reviewed before deletion.</span>}
            </div>}
          </div>

          {statement && !rec && <div role="alert" className={finance.notice}>
            {statement.filename} does not appear in this filtered list. Check the account and dates before uploading again.
          </div>}
          {rec && selected && <div className={finance.notice} role="status">
            <strong>{rec.filename}</strong> · {rec.id.slice(0, 8)} · {selected.period_start} to {selected.period_end} · {selected.bank_account}
          </div>}
          {rec && <BankRun rec={rec} />}
          {rec && !rec.final_brs && <BankOutstandingReview key={rec.id} rec={rec} onChange={setRec} />}
        {rec && <div className={`${finance.notice} ${finance.reconcileActions}`}>Jaxfor Finance reconciliation: {rec.status} {rec.source_document_id && <a style={{marginLeft:12,color:"#2444a8",textDecoration:"underline"}} href={`/documents/${rec.source_document_id}`}>View retained source statement</a>} <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={uploading} onClick={async () => { setUploading(true); setUploadError(null); try { setRec(await updateReconciliation(rec.id, { status: rec.status === "completed" ? "in_progress" : "completed" })); } catch (e) { setUploadError(e instanceof Error ? e.message : "Could not change reconciliation status"); } finally { setUploading(false); } }}>{rec.status === "completed" ? "Reopen for review" : "Sign off and generate BRS"}</Button></div>}

        {uploadError && (
            <div style={{ display: "flex", alignItems: "center", gap: "8px", padding: "10px 14px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "7px", fontSize: "12.5px", color: "#dc2626" }}>
              <AlertCircle size={13} /> {uploadError}
            </div>
          )}
        </div>

        {rec && (
          <>
            {/* Summary cards */}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 180px), 1fr))", gap: "12px" }}>
              {[
                { label: "Total Transactions", value: rec.summary.total, unit: "txns", color: "#192952", bg: "#ffffff" },
                { label: "Matched", value: rec.summary.matched, unit: "txns", color: "#059669", bg: "#f0fdf4" },
                { label: "Unmatched", value: rec.summary.unmatched, unit: "txns", color: "#b45309", bg: "#fef3c7" },
                { label: "Closing Balance", value: fmt(rec.summary.closing_balance), unit: "AED", color: "#2f52c4", bg: "#eaf0fb" },
              ].map(({ label, value, unit, color, bg }) => (
                <div key={label} style={{ padding: "14px 18px", background: bg, border: "1px solid #e3e8f2", borderTop: "var(--metric-edge)", borderRadius: "12px" }}>
                  <div style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: "6px" }}>{label}</div>
                  <div style={{ fontSize: "20px", fontWeight: 700, color, fontFamily: "monospace" }}>{value} <span style={{ fontSize: "12px", fontWeight: 500, color: "#5a6b89" }}>{unit}</span></div>
                </div>
              ))}
            </div>

            <section aria-label="Book and statement balance check" className={finance.panel} style={{ padding: "16px 20px" }}>
              <strong>Statement and book reconciliation</strong>
              {rec.statement_balance_check && <div style={{ display: "flex", gap: 24, flexWrap: "wrap", marginTop: 10, fontSize: 13 }}>
                <span>Opening: AED {fmt(rec.statement_balance_check.opening)}</span>
                <span>Net movement: AED {fmt(rec.statement_balance_check.net_movement)}</span>
                <span>Expected closing: AED {fmt(rec.statement_balance_check.expected_closing)}</span>
                <strong style={{ color: rec.statement_balance_check.balanced ? "#059669" : "#dc2626" }}>Statement closing: AED {fmt(rec.statement_balance_check.statement_closing)} · Difference AED {fmt(rec.statement_balance_check.difference)} · {rec.statement_balance_check.balanced ? "Agrees" : "Missing or incorrect statement items"}</strong>
              </div>}
              {rec.book_reconciliation?.available ? <div style={{ display: "flex", gap: 24, flexWrap: "wrap", marginTop: 10, fontSize: 13 }}>
                <span>Book balance: AED {fmt(rec.book_reconciliation.book_balance ?? 0)}</span>
                <span>Statement closing: AED {fmt(rec.book_reconciliation.statement_balance ?? rec.summary.closing_balance)}</span>
                <span>Adjusted book: AED {fmt(rec.book_reconciliation.adjusted_book_balance ?? 0)}</span>
                <strong style={{ color: rec.book_reconciliation.balanced ? "#059669" : "#dc2626" }}>Difference: AED {fmt(rec.book_reconciliation.variance ?? 0)} · {rec.book_reconciliation.balanced ? "Balanced" : "Needs review"}</strong>
              </div> : <p style={{ margin: "8px 0 0", color: "#b45309", fontSize: 13 }}>{rec.book_reconciliation?.error || "Tally book balance is not available; completion will stay blocked."}</p>}
            </section>

            {/* Unmatched first */}
            {unmatched.length > 0 && (
              <div className={finance.panel}>
                <div style={{ padding: "12px 20px", borderBottom: "1px solid #e3e8f2", background: "#fef3c7", display: "flex", alignItems: "center", gap: "8px" }}>
                  <AlertCircle size={13} color="#b45309" />
                  <h2 className={finance.panelTitle}>{unmatched.length} transactions need review</h2>
                </div>
                <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className={`${finance.table} action-table`}>
                  <thead>
                    <tr style={{ borderBottom: "1px solid #e3e8f2" }}>
                      {["Date", "Description", "Debit", "Credit", "Status", "Voucher reference", ""].map(h => (
                        <th key={h} style={{ padding: "9px 16px", textAlign: h === "Debit" || h === "Credit" ? "right" : "left", fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em", whiteSpace: "nowrap" }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {unmatched.map((txn, i) => (
                      <tr key={txn.id} style={{ borderBottom: i < unmatched.length - 1 ? "1px solid #f5f5f5" : "none" }}>
                        <td style={{ padding: "10px 16px", fontSize: "12px", color: "#525252", whiteSpace: "nowrap" }}>{txn.date}</td>
                        <td style={{ padding: "10px 16px", fontSize: "13px", color: "#192952", maxWidth: "240px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={txn.reference || undefined}>{txn.description}{txn.reference ? <span style={{ display: "block", fontSize: "10px", color: "#737373" }}>Ref: {txn.reference}</span> : null}</td>
                        <td style={{ padding: "10px 16px", textAlign: "right", fontSize: "13px", color: txn.debit > 0 ? "#dc2626" : "#c0c0c0" }}>{txn.debit > 0 ? fmt(txn.debit) : "—"}</td>
                        <td style={{ padding: "10px 16px", textAlign: "right", fontSize: "13px", color: txn.credit > 0 ? "#059669" : "#c0c0c0" }}>{txn.credit > 0 ? fmt(txn.credit) : "—"}</td>
                        <td style={{ padding: "10px 16px" }}><StatusPill matched={false} /></td>
                        <td style={{ padding: "10px 16px" }}>
                          {matchingId === txn.id ? (
                            <input
                              autoFocus
                              value={matchInput[txn.id] ?? txn.suggested_voucher_id ?? ""}
                              onChange={e => setMatchInput(p => ({ ...p, [txn.id]: e.target.value }))}
                              onKeyDown={e => { if (e.key === "Enter") handleMatch(txn); if (e.key === "Escape") setMatchingId(null); }}
                              placeholder="e.g. PAY-2605-010 or voucher ID"
                              style={{ height: "30px", padding: "0 10px", border: "1px solid #2f52c4", borderRadius: "6px", fontSize: "12.5px", width: "220px", outline: "none" }}
                            />
                          ) : (
                            <span style={{ fontSize: "12px", color: txn.suggested ? "#b45309" : "#c0c0c0" }}>
                              {txn.suggested ? `Suggested: ${txn.suggested}` : rec.workflow?.review?.[txn.id] || "No suggestion"}
                              {txn.suggested_voucher ? <span style={{ display: "block", color: "#525252", marginTop: 4, lineHeight: 1.5 }}>
                                {txn.suggested_voucher.party || "Party not identified"} · {txn.suggested_voucher.date || "Date unavailable"} · AED {fmt(txn.suggested_voucher.amount)} · {txn.suggested_voucher.verified ? "Posted and verified" : `Draft: ${txn.suggested_voucher.status}`}
                                {txn.suggested_voucher.bill_ref ? ` · Bill ${txn.suggested_voucher.bill_ref}` : ""}
                              </span> : null}
                            </span>
                          )}
                        </td>
                        <td style={{ padding: "10px 16px", whiteSpace: "nowrap" }}>
                          {matchingId === txn.id ? (
                            <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "6px" }}>
                              <input aria-label="Reason for delayed bank clearance" placeholder="Reason for late clearance, if needed" value={matchReason[txn.id]||""} onChange={e=>setMatchReason(old=>({...old,[txn.id]:e.target.value}))} />
                              <button onClick={() => handleMatch(txn)} style={{ height: "28px", padding: "0 10px", background: "#2f52c4", color: "#fff", border: "none", borderRadius: "6px", fontSize: "12px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>Save</button>
                              <button onClick={() => setMatchingId(null)} style={{ height: "28px", padding: "0 10px", background: "#f5f5f5", border: "1px solid #e0e0e0", borderRadius: "6px", fontSize: "12px", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>Cancel</button>
                              {matchError ? <span role="alert" style={{ flexBasis: "100%", color: "#dc2626", fontSize: 12, whiteSpace: "normal" }}>{matchError}</span> : null}
                            </div>
                          ) : (
                            <button onClick={() => { setMatchError(null); setMatchingId(txn.id); }}
                              style={{ display: "flex", alignItems: "center", gap: "5px", height: "28px", padding: "0 10px", background: "#f5f5f5", border: "1px solid #e0e0e0", borderRadius: "6px", fontSize: "12px", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
                              onMouseEnter={e => (e.currentTarget.style.background = "#e3e8f2")}
                              onMouseLeave={e => (e.currentTarget.style.background = "#f5f5f5")}
                            >
                              <Link2 size={11} /> Match
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table></div>
              </div>
            )}

            {/* Matched transactions */}
            <div className={finance.panel}>
              <div style={{ padding: "12px 20px", borderBottom: "1px solid #e3e8f2", display: "flex", alignItems: "center", gap: "8px" }}>
                <CheckCircle size={13} color="#059669" />
                <h2 className={finance.panelTitle}>{matched.length} matched transactions</h2>
                <span style={{ marginLeft: "auto", fontSize: "12px", color: "#5a6b89" }}>{rec.filename}</span>
              </div>
              <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className={`${finance.table} action-table`}>
                <thead>
                  <tr style={{ borderBottom: "1px solid #e3e8f2" }}>
                    {["Date", "Description", "Debit", "Credit", "Balance", "Status", "Voucher reference"].map(h => (
                      <th key={h} style={{ padding: "9px 16px", textAlign: h === "Debit" || h === "Credit" || h === "Balance" ? "right" : "left", fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em", whiteSpace: "nowrap" }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {matched.map((txn, i) => (
                    <tr key={txn.id} style={{ borderBottom: i < matched.length - 1 ? "1px solid #f5f5f5" : "none" }}>
                      <td style={{ padding: "10px 16px", fontSize: "12px", color: "#525252", whiteSpace: "nowrap" }}>{txn.date}</td>
                      <td style={{ padding: "10px 16px", fontSize: "13px", color: "#192952", maxWidth: "220px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={txn.reference || undefined}>{txn.description}{txn.reference ? <span style={{ display: "block", fontSize: "10px", color: "#737373" }}>Ref: {txn.reference}</span> : null}</td>
                      <td style={{ padding: "10px 16px", textAlign: "right", fontSize: "13px", color: txn.debit > 0 ? "#dc2626" : "#c0c0c0" }}>{txn.debit > 0 ? fmt(txn.debit) : "—"}</td>
                      <td style={{ padding: "10px 16px", textAlign: "right", fontSize: "13px", color: txn.credit > 0 ? "#059669" : "#c0c0c0" }}>{txn.credit > 0 ? fmt(txn.credit) : "—"}</td>
                      <td style={{ padding: "10px 16px", textAlign: "right", fontSize: "13px", color: "#525252" }}>{fmt(txn.balance)}</td>
                      <td style={{ padding: "10px 16px" }}><StatusPill matched={true} /></td>
                      <td style={{ padding: "10px 16px", fontSize: "12.5px", color: "#525252" }}>{txn.suggested_voucher ? <>{txn.suggested_voucher.reference || txn.tally_ref || "Tally voucher"}<span style={{ display: "block", fontSize: 11, color: "#737373" }}>{txn.suggested_voucher.party} · {txn.suggested_voucher.date} · AED {fmt(txn.suggested_voucher.amount)}</span></> : txn.tally_ref ?? "—"}
                        {rec?.status === "in_progress" && <button type="button" style={{display:"block",color:"#2444a8",textDecoration:"underline"}} disabled={uploading}
                          onClick={async () => {
                            setUploading(true);
                            try { setRec(await unmatchTransaction(rec.id, txn.id)); }
                            catch (error) { setUploadError(error instanceof Error ? error.message : "Unable to unmatch"); }
                            finally { setUploading(false); }
                          }}>Undo match</button>}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            </div>
          </>
        )}

        {!rec && !uploading && (
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "10px", padding: "60px 20px" }}>
            <Upload size={28} color="#d4d4d4" />
            <p style={{ fontSize: "13px", fontWeight: 500, color: "#525252", margin: 0 }}>Upload a bank statement to begin reconciliation</p>
            <p style={{ fontSize: "12px", color: "#5a6b89", margin: 0 }}>Upload a statement to review voucher matches and outstanding bank items.</p>
          </div>
        )}
      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
