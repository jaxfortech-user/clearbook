"use client";

import { useState, useEffect } from "react";
import Link from "next/link";
import { Topbar } from "@/components/layout/topbar";
import { ArrowUpRight, Plus, Search, X, Loader2, AlertCircle, Users, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import styles from "./clients.module.css";
import { getClients, createClient, deleteClient, type Client } from "@/lib/api";

const cols = ["Client name", "TRN", "Type", "Status", "Documents", "Last activity", "Actions"];

const ENTITY_TYPES = ["LLC", "FZE", "FZCO", "Co.", "LLP", "Sole Proprietorship", "Branch", "Representative Office"];

const INDUSTRIES = [
  "Trading", "Real Estate", "Logistics & Freight", "Construction",
  "Hospitality", "Retail", "Manufacturing", "IT & Technology",
  "Healthcare", "Education", "Professional Services", "Other",
];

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

const inputStyle = {
  height: "34px", padding: "0 10px", borderRadius: "7px",
  border: "1px solid #e0e0e0", fontSize: "13px", color: "#192952",
  background: "#ffffff", outline: "none", width: "100%",
  fontFamily: "var(--font-family-sans)", boxSizing: "border-box" as const,
};

export default function ClientsPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [search, setSearch] = useState("");
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<Client | null>(null);

  // Modal state
  const [showModal, setShowModal] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [form, setForm] = useState({
    name: "", trn: "", type: "LLC", email: "",
    phone: "", contactPerson: "", industry: "", address: "",
  });

  useEffect(() => {
    setLoading(true);
    getClients()
      .then(setClients)
      .catch(e => setLoadError(e.message || "Failed to load clients"))
      .finally(() => setLoading(false));
  }, []);

  const filtered = clients.filter(c =>
    c.name.toLowerCase().includes(search.toLowerCase()) || (c.trn ?? "").includes(search)
  );

  function openModal() {
    setForm({ name: "", trn: "", type: "LLC", email: "", phone: "", contactPerson: "", industry: "", address: "" });
    setSaveError("");
    setShowModal(true);
  }

  function closeModal() {
    if (saving) return;
    setShowModal(false);
  }

  function set(field: string, value: string) {
    setForm(prev => ({ ...prev, [field]: value }));
  }

  async function handleDelete(client: Client) {
    setDeletingId(client.id);
    try {
      await deleteClient(client.id);
      setClients(prev => prev.filter(c => c.id !== client.id));
    } finally {
      setDeletingId(null);
      setConfirmDelete(null);
    }
  }

  async function handleSave() {
    if (!form.name.trim()) { setSaveError("Company name is required."); return; }
    if (!form.trn.trim()) { setSaveError("TRN is required."); return; }
    setSaveError("");
    setSaving(true);
    try {
      const created = await createClient({
        name: form.name.trim(),
        trn: form.trn.trim(),
        type: form.type,
        contact_email: form.email.trim() || undefined,
        contact_phone: form.phone.trim() || undefined,
        contact_name: form.contactPerson.trim() || undefined,
        industry: form.industry || undefined,
      });
      setClients(prev => [created, ...prev]);
      setShowModal(false);
    } catch (e: unknown) {
      setSaveError(e instanceof Error ? e.message : "Failed to create client.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar
        title="Clients"
        subtitle={loading ? "Loading…" : `${clients.length} total clients`}
        actions={
          <Button type="button" onClick={openModal}><Plus aria-hidden /> Add Client</Button>
        }
      />

      <main className={styles.content}>

        {/* Loading */}
        {loading && (
          <div style={{ display: "flex", alignItems: "center", justifyContent: "center", padding: "80px 0", gap: "10px" }}>
            <Loader2 size={18} color="#2f52c4" style={{ animation: "spin 1s linear infinite" }} />
            <span style={{ fontSize: "13px", color: "#5a6b89" }}>Loading clients…</span>
          </div>
        )}

        {/* Error */}
        {!loading && loadError && (
          <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{loadError}</span>
            <button
              onClick={() => { setLoadError(""); setLoading(true); getClients().then(setClients).catch(e => setLoadError(e.message)).finally(() => setLoading(false)); }}
              style={{ marginLeft: "auto", fontSize: "12px", color: "#2f52c4", background: "none", border: "none", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
            >Retry</button>
          </div>
        )}

        {!loading && !loadError && (
          <section className={styles.directory} aria-labelledby="client-directory">
            <div className={styles.directoryHeader}>
              <h2 id="client-directory"><Users size={18} aria-hidden /> Client directory</h2>
            </div>
            <div className={styles.toolbar}>
              <label className={styles.search}>
                <Search size={16} aria-hidden />
                <input type="search" aria-label="Search by client name or TRN"
                  placeholder="Search by name or TRN…" value={search} onChange={e => setSearch(e.target.value)} />
              </label>
              {search.trim() && <span className={styles.resultCount} role="status">{filtered.length} of {clients.length} clients</span>}
            </div>
            <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="client-directory">
              <table className={styles.table}>
                <thead>
                  <tr>{cols.map(column => <th key={column} scope="col">{column}</th>)}</tr>
                </thead>
                <tbody>
                  {filtered.map(client => (
                    <tr key={client.id}>
                      <th scope="row">
                        <Link className={styles.clientName} href={`/clients/${client.id}`}>{client.name}</Link>
                      </th>
                      <td className={styles.trn}>{client.trn || "—"}</td>
                      <td>{client.type}</td>
                      <td><span className={styles.status} data-status={client.status}>{client.status}</span></td>
                      <td>{client.docs ?? 0}</td>
                      <td>{client.lastActivity ?? "—"}</td>
                      <td>
                        <div className={styles.actions}>
                          <Link className={styles.view} href={`/clients/${client.id}`} aria-label={`View ${client.name}`}>
                            View <ArrowUpRight size={14} aria-hidden />
                          </Link>
                          <button type="button" className={styles.delete} aria-label={`Delete ${client.name}`}
                            onClick={() => setConfirmDelete(client)}><Trash2 size={15} aria-hidden /></button>
                        </div>
                      </td>
                    </tr>
                  ))}
                  {!filtered.length && (
                    <tr><td colSpan={cols.length} className={styles.empty}>
                      {search.trim() ? "No clients match your search." : "No clients yet. Add a client to get started."}
                    </td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
        )}
      </main>

      {/* ── ADD CLIENT MODAL ── */}
      {showModal && (
        <div
          onClick={closeModal}
          style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.3)", backdropFilter: "blur(4px)", zIndex: 100, display: "flex", alignItems: "center", justifyContent: "center", padding: "20px" }}
        >
          <div
            onClick={e => e.stopPropagation()}
            style={{ background: "#ffffff", borderRadius: "14px", boxShadow: "0 20px 60px rgba(0,0,0,0.15)", width: "100%", maxWidth: "520px", maxHeight: "90vh", overflow: "auto", display: "flex", flexDirection: "column" }}
          >
            {/* Header */}
            <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", justifyContent: "space-between", padding: "18px 20px", borderBottom: "1px solid #e3e8f2", flexShrink: 0 }}>
              <div>
                <h2 style={{ fontSize: "15px", fontWeight: 650, color: "#192952", letterSpacing: "-0.2px" }}>Add New Client</h2>
                <p style={{ fontSize: "12px", color: "#5a6b89", marginTop: "2px" }}>Enter the company details below</p>
              </div>
              <button
                onClick={closeModal}
                style={{ width: "28px", height: "28px", display: "flex", alignItems: "center", justifyContent: "center", background: "#f5f5f5", border: "none", borderRadius: "7px", cursor: "pointer" }}
                onMouseEnter={e => (e.currentTarget.style.background = "#e3e8f2")}
                onMouseLeave={e => (e.currentTarget.style.background = "#f5f5f5")}
              >
                <X size={14} color="#525252" />
              </button>
            </div>

            {/* Form */}
            <div style={{ padding: "20px", display: "flex", flexDirection: "column", gap: "14px", flex: 1 }}>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "12px" }}>
                <Field label="Company Name" required>
                  <input value={form.name} onChange={e => set("name", e.target.value)} placeholder="Al Faris Trading LLC"
                    style={inputStyle} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
                </Field>
                <Field label="TRN" required>
                  <input value={form.trn} onChange={e => set("trn", e.target.value)} placeholder="100234567890003"
                    style={{ ...inputStyle, fontFamily: "monospace" }} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
                </Field>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "12px" }}>
                <Field label="Entity Type" required>
                  <select value={form.type} onChange={e => set("type", e.target.value)}
                    style={{ ...inputStyle, cursor: "pointer" }} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")}>
                    {ENTITY_TYPES.map(t => <option key={t} value={t}>{t}</option>)}
                  </select>
                </Field>
                <Field label="Industry">
                  <select value={form.industry} onChange={e => set("industry", e.target.value)}
                    style={{ ...inputStyle, cursor: "pointer" }} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")}>
                    <option value="">Select industry…</option>
                    {INDUSTRIES.map(ind => <option key={ind} value={ind}>{ind}</option>)}
                  </select>
                </Field>
              </div>

              <Field label="Contact Person">
                <input value={form.contactPerson} onChange={e => set("contactPerson", e.target.value)} placeholder="Mohammed Al Rashid"
                  style={inputStyle} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
              </Field>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "12px" }}>
                <Field label="Email">
                  <input type="email" value={form.email} onChange={e => set("email", e.target.value)} placeholder="accounts@company.ae"
                    style={inputStyle} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
                </Field>
                <Field label="Phone">
                  <input value={form.phone} onChange={e => set("phone", e.target.value)} placeholder="+971 4 XXX XXXX"
                    style={inputStyle} onFocus={e => (e.target.style.borderColor = "#2f52c4")} onBlur={e => (e.target.style.borderColor = "#e0e0e0")} />
                </Field>
              </div>

              <Field label="Address">
                <input value={form.address} onChange={e => set("address", e.target.value)} placeholder="Office 402, Business Bay, Dubai"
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
                {saving ? "Saving…" : "Add Client"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── DELETE CONFIRM DIALOG ── */}
      {confirmDelete && (
        <div
          onClick={() => { if (!deletingId) setConfirmDelete(null); }}
          style={{ position: "fixed", inset: 0, background: "rgb(23 37 75 / 45%)", backdropFilter: "blur(4px)", zIndex: 200, display: "flex", alignItems: "center", justifyContent: "center", padding: "20px" }}
        >
          <div
            onClick={e => e.stopPropagation()}
            style={{ background: "#ffffff", borderRadius: "12px", boxShadow: "0 20px 60px rgba(0,0,0,0.15)", width: "100%", maxWidth: "420px", padding: "24px" }}
          >
            <div style={{ display: "flex", alignItems: "flex-start", gap: "14px", marginBottom: "20px" }}>
              <div style={{ width: "38px", height: "38px", borderRadius: "10px", background: "#fef2f2", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                <Trash2 size={16} color="#dc2626" />
              </div>
              <div>
                <h3 style={{ fontSize: "14px", fontWeight: 650, color: "#192952", marginBottom: "4px" }}>Delete Company</h3>
                <p style={{ fontSize: "13px", color: "#525252", lineHeight: 1.5 }}>
                  This will permanently delete <strong>{confirmDelete.name}</strong> and all its documents and vouchers. This cannot be undone.
                </p>
              </div>
            </div>
            <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px", justifyContent: "flex-end" }}>
              <button
                onClick={() => setConfirmDelete(null)}
                disabled={!!deletingId}
                style={{ height: "32px", padding: "0 14px", background: "none", border: "1px solid #e3e8f2", borderRadius: "7px", fontSize: "13px", color: "#525252", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
              >Cancel</button>
              <button
                onClick={() => handleDelete(confirmDelete)}
                disabled={!!deletingId}
                style={{ height: "32px", padding: "0 14px", background: deletingId ? "#f5f5f5" : "#dc2626", color: deletingId ? "#5a6b89" : "#fff", border: "none", borderRadius: "7px", fontSize: "13px", fontWeight: 600, cursor: deletingId ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
              >
                {deletingId ? <><Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} /> Deleting…</> : "Delete Company"}
              </button>
            </div>
          </div>
        </div>
      )}

      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
