"use client";

import { chosenCompany, rememberCompany } from "@/lib/company-selection";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import styles from "./vouchers.module.css";
import { Topbar } from "@/components/layout/topbar";
import { AlertCircle, ArrowUpRight, Loader2, Plus, Receipt, Trash2, X } from "lucide-react";
import { getVouchers, getClients, createVoucher, approveVoucher, deleteVoucher, type Voucher, type Client } from "@/lib/api";

const cols = ["Reference", "Client", "Description", "Amount", "Type", "Status", "Actions"];
const statusLabels: Record<string, string> = {
  pending: "Pending approval",
  pending_approval: "Pending approval",
  posted_to_tally: "Posted to Tally",
  queued_for_tally: "Queued for Tally",
  cancelled_in_tally: "Cancelled in Tally",
};

function voucherDescription(voucher: Voucher) {
  return voucher.narration?.trim() || voucher.description?.trim() || voucher.party_name?.trim() || "—";
}

const VOUCHER_TYPES = ["Expense", "Income", "Journal", "Payment", "Receipt", "Contra"];

const inputStyle = {
  height: "34px", padding: "0 10px", borderRadius: "7px",
  border: "1px solid #e0e0e0", fontSize: "13px", color: "#192952",
  background: "#ffffff", outline: "none", width: "100%",
  fontFamily: "var(--font-family-sans)", boxSizing: "border-box" as const,
};

function Field({ label, required, children }: { label: string; required?: boolean; children: React.ReactNode }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
      <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252", letterSpacing: "0.01em" }}>
        {label}{required && <span style={{ color: "#dc2626", marginLeft: "2px" }}>*</span>}
      </label>
      {children}
    </div>
  );
}

export default function VouchersPage() {
  const [vouchers, setVouchers] = useState<Voucher[]>([]);
  const [clients, setClients] = useState<Client[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [showVoided, setShowVoided] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState("");
  const [approvingId, setApprovingId] = useState<string | null>(null);

  // Modal state
  const [showModal, setShowModal] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [form, setForm] = useState({
    clientId: "", description: "", amount: "",
    type: "Expense", date: "", reference: "", narration: "",
  });

  const fetchData = (includeVoided = showVoided) => {
    setLoading(true);
    setLoadError("");
    Promise.all([
      getVouchers({ include_voided: includeVoided }),
      getClients().catch(() => [] as Client[]),
    ])
      .then(([vouchersData, clientsData]) => {
        setVouchers(vouchersData);
        setClients(clientsData);
      })
      .catch(e => setLoadError(e.message || "Failed to load vouchers"))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    fetchData();
  }, []);

  const pendingCount = vouchers.filter(v => v.status === "pending" || v.status === "pending_approval").length;

  function set(field: string, value: string) {
    setForm(prev => ({ ...prev, [field]: value }));
  }

  function openModal() {
    const today = new Date().toISOString().split("T")[0];
    setForm({ clientId: chosenCompany(clients), description: "", amount: "", type: "Expense", date: today, reference: "", narration: "" });
    setSaveError("");
    setShowModal(true);
  }

  function closeModal() {
    if (saving) return;
    setShowModal(false);
  }

  async function handleSave() {
    if (!form.clientId) { setSaveError("Please select a client."); return; }
    if (!form.description.trim()) { setSaveError("Description is required."); return; }
    if (!form.amount || isNaN(Number(form.amount)) || Number(form.amount) <= 0) { setSaveError("Enter a valid amount."); return; }
    if (!form.date) { setSaveError("Date is required."); return; }
    setSaveError("");
    setSaving(true);
    try {
      const narration = [form.description.trim(), form.reference.trim() && `Reference: ${form.reference.trim()}`, form.narration.trim()].filter(Boolean).join("\n");
      const created = await createVoucher({
        client_id: form.clientId,
        amount: Number(form.amount),
        voucher_type: form.type,
        voucher_date: form.date,
        narration,
      });
      setVouchers(prev => [created, ...prev]);
      setShowModal(false);
    } catch (e: unknown) {
      setSaveError(e instanceof Error ? e.message : "Failed to create voucher.");
    } finally {
      setSaving(false);
    }
  }

  async function handleApprove(id: string) {
    setApprovingId(id);
    setActionError("");
    try {
      const result = await approveVoucher(id);
      setVouchers(prev => prev.map(v => v.id === id ? { ...v, status: result.status, raw_status: result.status } : v));
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Could not approve voucher.");
    } finally {
      setApprovingId(null);
    }
  }

  async function handleDeleteVoucher(v: Voucher) {
    const reference = v.reference_number || v.narration || v.description || v.id;
    if (!confirm(`Remove this voucher from the active list?\n\n${reference}\n\nThis voids it before Tally posting and keeps the audit/source record. Vouchers already posted to Tally cannot be deleted.`)) return;
    setDeletingId(v.id);
    setActionError("");
    try {
      await deleteVoucher(v.id);
      setVouchers(prev => prev.filter(item => item.id !== v.id));
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Could not remove voucher.");
    } finally {
      setDeletingId(null);
    }
  }

  function resolveClientName(v: Voucher) {
    const id = v.client_id || v.client;
    return v.client_name || clients.find(client => client.id === id)?.name || (id ? `${id.slice(0, 8)}…` : "—");
  }

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar
        title="Vouchers"
        subtitle={loading ? "Loading…" : `${vouchers.length} voucher${vouchers.length !== 1 ? "s" : ""}`}
        actions={
          <Button type="button" onClick={openModal}><Plus aria-hidden /> New Voucher</Button>
        }
      />

      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: "16px" }}>

        {/* Loading */}
        {loading && (
          <div style={{ display: "flex", alignItems: "center", justifyContent: "center", padding: "80px 0", gap: "10px" }}>
            <Loader2 size={18} color="#2f52c4" style={{ animation: "spin 1s linear infinite" }} />
            <span style={{ fontSize: "13px", color: "#5a6b89" }}>Loading vouchers…</span>
          </div>
        )}

        {/* Error */}
        {!loading && loadError && (
          <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{loadError}</span>
            <button onClick={() => fetchData()} style={{ marginLeft: "auto", fontSize: "12px", color: "#2f52c4", background: "none", border: "none", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>Retry</button>
          </div>
        )}

        {!loading && !loadError && (
          <>
            {/* Pending alert */}
            {pendingCount > 0 && (
              <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef3c7", border: "1px solid #b45309", borderRadius: "8px" }}>
                <AlertCircle size={14} color="#b45309" />
                <p style={{ fontSize: "13px", color: "#b45309", margin: 0 }}>
                  <strong>{pendingCount} voucher{pendingCount !== 1 ? "s" : ""}</strong> awaiting your approval
                </p>
              </div>
            )}

            <section className={styles.register} aria-labelledby="voucher-register-title">
              <header className={styles.registerHeader}>
                <h2 id="voucher-register-title"><Receipt size={18} aria-hidden /> Voucher register</h2>
              </header>
              <div className={styles.toolbar}>
                <span>{vouchers.filter(v => v.status === "approved").length} approved</span>
                <Button type="button" variant="secondary" size="sm" aria-pressed={showVoided} onClick={() => {
                  const next = !showVoided;
                  setShowVoided(next);
                  fetchData(next);
                }}>{showVoided ? "Hide removed" : "Show removed"}</Button>
              </div>
              {actionError && <p className={styles.error} role="alert">{actionError}</p>}
              {vouchers.length === 0 ? (
                <p className={styles.empty}>No vouchers yet. Create your first voucher to get started.</p>
              ) : (
                <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="voucher-register-title">
                  <table className={styles.table}>
                    <thead><tr>{cols.map(label => <th key={label} scope="col">{label}</th>)}</tr></thead>
                    <tbody>
                      {vouchers.map(v => {
                        const rawStatus = v.raw_status || v.status;
                        const canDelete = ["draft", "pending_approval", "approved", "rejected"].includes(rawStatus)
                          && !Object.keys(v.tally_linked_posting || {}).length && !v.tally_voucher_id;
                        const reference = v.reference_number || v.voucher_number || v.id.slice(0, 8);
                        const type = v.voucher_type?.trim() || v.type?.trim();
                        const pending = v.status === "pending" || v.status === "pending_approval";
                        return (
                          <tr key={v.id}>
                            <th scope="row" title={v.id}><Link className={styles.reference} href={`/vouchers/${v.id}`}>{reference}</Link></th>
                            <td>{resolveClientName(v)}</td>
                            <td className={styles.description}>{voucherDescription(v)}</td>
                            <td className={styles.amount}>{Number(v.amount).toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</td>
                            <td>{type ? <span className={styles.type}>{type}</span> : "—"}</td>
                            <td><span className={styles.status} data-status={v.status}>{statusLabels[v.status] || v.status.replaceAll("_", " ")}</span></td>
                            <td>
                              <div className={styles.actions}>
                                <Link className={styles.view} href={`/vouchers/${v.id}`} aria-label={`View voucher ${reference}`}>View <ArrowUpRight size={14} aria-hidden /></Link>
                                {pending && <Button type="button" size="sm" disabled={approvingId !== null} onClick={() => void handleApprove(v.id)}>{approvingId === v.id ? "Approving…" : "Approve"}</Button>}
                                {canDelete && <button type="button" className={styles.remove} aria-label={`Remove voucher ${reference}`} disabled={deletingId === v.id} onClick={() => void handleDeleteVoucher(v)}><Trash2 size={15} aria-hidden /></button>}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        )}
      </div>

      {/* ── NEW VOUCHER MODAL ── */}
      {showModal && (
        <div
          onClick={closeModal}
          style={{ position: "fixed", inset: 0, background: "rgb(23 37 75 / 45%)", backdropFilter: "blur(4px)", zIndex: 100, display: "flex", alignItems: "center", justifyContent: "center", padding: "20px" }}
        >
          <div
            onClick={e => e.stopPropagation()}
            style={{ background: "#ffffff", borderRadius: "14px", boxShadow: "0 20px 60px rgba(0,0,0,0.15)", width: "100%", maxWidth: "520px", maxHeight: "90vh", overflow: "auto", display: "flex", flexDirection: "column" }}
          >
            {/* Header */}
            <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", justifyContent: "space-between", padding: "18px 20px", borderBottom: "1px solid #e3e8f2", flexShrink: 0 }}>
              <div>
                <h2 style={{ fontSize: "15px", fontWeight: 650, color: "#192952", letterSpacing: "-0.2px" }}>New Voucher</h2>
                <p style={{ fontSize: "12px", color: "#5a6b89", marginTop: "2px" }}>Enter the voucher details below</p>
              </div>
              <button onClick={closeModal} style={{ width: "28px", height: "28px", display: "flex", alignItems: "center", justifyContent: "center", background: "#f5f5f5", border: "none", borderRadius: "7px", cursor: "pointer" }}
                onMouseEnter={e => (e.currentTarget.style.background = "#e3e8f2")}
                onMouseLeave={e => (e.currentTarget.style.background = "#f5f5f5")}
              >
                <X size={14} color="#525252" />
              </button>
            </div>

            {/* Form */}
            <div style={{ padding: "20px", display: "flex", flexDirection: "column", gap: "14px", flex: 1 }}>

              <Field label="Client" required>
                <select value={form.clientId} onChange={e => set("clientId", rememberCompany(e.target.value))}
                  style={{ ...inputStyle, cursor: "pointer", color: form.clientId ? "#192952" : "#5a6b89" }}
                  onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")}
                >
                  <option value="">Select client…</option>
                  {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              </Field>

              <Field label="Description" required>
                <input value={form.description} onChange={e => set("description", e.target.value)} placeholder="Office rent — Dec 2024"
                  style={inputStyle} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
              </Field>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "12px" }}>
                <Field label="Amount (AED)" required>
                  <input type="number" min="0" step="0.01" value={form.amount} onChange={e => set("amount", e.target.value)} placeholder="0.00"
                    style={{ ...inputStyle, fontFamily: "monospace" }} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
                </Field>
                <Field label="Type" required>
                  <select value={form.type} onChange={e => set("type", e.target.value)}
                    style={{ ...inputStyle, cursor: "pointer" }}
                    onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")}
                  >
                    {VOUCHER_TYPES.map(t => <option key={t} value={t}>{t}</option>)}
                  </select>
                </Field>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "12px" }}>
                <Field label="Date" required>
                  <input type="date" value={form.date} onChange={e => set("date", e.target.value)}
                    style={inputStyle} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
                </Field>
                <Field label="Reference (in narration)">
                  <input value={form.reference} onChange={e => set("reference", e.target.value)} placeholder="INV-2024-001"
                    style={{ ...inputStyle, fontFamily: "monospace" }} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
                </Field>
              </div>

              <Field label="Narration">
                <input value={form.narration} onChange={e => set("narration", e.target.value)} placeholder="Additional notes…"
                  style={inputStyle} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
              </Field>

              {saveError && (
                <p style={{ fontSize: "12.5px", color: "#dc2626", background: "#fef2f2", border: "1px solid #fca5a5", padding: "8px 12px", borderRadius: "7px" }}>
                  {saveError}
                </p>
              )}
            </div>

            {/* Footer */}
            <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", justifyContent: "flex-end", gap: "8px", padding: "14px 20px", borderTop: "1px solid #e3e8f2", flexShrink: 0 }}>
              <button onClick={closeModal} disabled={saving}
                style={{ height: "32px", padding: "0 14px", background: "none", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "12.5px", color: "#525252", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
                onMouseEnter={e => (e.currentTarget.style.background = "#f5f5f5")}
                onMouseLeave={e => (e.currentTarget.style.background = "none")}
              >Cancel</button>
              <button onClick={handleSave} disabled={saving}
                style={{ height: "32px", padding: "0 16px", background: saving ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: saving ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
                onMouseEnter={e => { if (!saving) e.currentTarget.style.background = "#2444a8"; }}
                onMouseLeave={e => { if (!saving) e.currentTarget.style.background = "#2f52c4"; }}
              >
                {saving && <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} />}
                {saving ? "Saving…" : "Create Voucher"}
              </button>
            </div>
          </div>
        </div>
      )}

      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
