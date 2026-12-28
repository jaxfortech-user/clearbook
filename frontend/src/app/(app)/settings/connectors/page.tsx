"use client";

import { useEffect, useMemo, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import styles from "@/components/tally-workspace.module.css";
import { TallyPairingWizard } from "@/components/tally-pairing-wizard";
import {
  AlertCircle, CheckCircle, Loader2, Plug, Copy, Check, Download,
  Plus, RefreshCw, Trash2, Search, Monitor,
} from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const EXE_URL = "https://github.com/jaxfortech-user/clearbook/releases/download/connector-latest/ClearbookConnector.exe";

type ConnectorClient = { id: string; name: string; company_open?: boolean | null };
type Connector = {
  id: string;
  name: string;
  status: string;
  last_seen_at: string | null;
  clients: ConnectorClient[];
};
type ClientRow = { id: string; name: string; connector_id: string | null };
type Listing = {
  connectors: Connector[];
  unassigned_clients: ConnectorClient[];
  all_clients: ClientRow[];
};
type NewKey = { id: string; name: string; api_key: string; config_template: Record<string, unknown> };

const STATUS: Record<string, { color: string; label: string }> = {
  connected:    { color: "#059669", label: "PC online · Tally responding" },
  checking: { color: "#2f52c4", label: "Checking Tally" },
  no_company: { color: "#925900", label: "Open a company in Tally" },
  tally_unresponsive: { color: "#b42318", label: "Tally is not responding · checking again automatically" },
  tally_offline:{ color: "#f59e0b", label: "Connector running, Tally closed" },
  offline:      { color: "#5a6b89", label: "Offline" },
};

function authHeaders(): HeadersInit {
  const t = typeof window !== "undefined" ? localStorage.getItem("clearbook_token") : null;
  return t ? { Authorization: `Bearer ${t}`, "Content-Type": "application/json" } : { "Content-Type": "application/json" };
}

async function downloadSetupFile(connectorId: string, request: typeof fetch = fetch) {
  const res = await request(`${API}/api/v1/connector/connectors/${connectorId}/setup-file`, { headers: authHeaders() });
  if (!res.ok) throw new Error("Could not download the setup file");
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "clearbook-setup.json";
  a.click();
  URL.revokeObjectURL(url);
}

function timeAgo(iso: string | null): string {
  if (!iso) return "never";
  const secs = Math.max(0, Math.floor((Date.now() - new Date(iso + (iso.endsWith("Z") ? "" : "Z")).getTime()) / 1000));
  if (secs < 60) return "just now";
  if (secs < 3600) return `${Math.floor(secs / 60)} min ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)} h ago`;
  return `${Math.floor(secs / 86400)} d ago`;
}

const btn = (primary?: boolean, danger?: boolean) => ({
  height: "34px", padding: "0 14px", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600,
  fontFamily: "var(--font-family-sans)", cursor: "pointer", display: "inline-flex", alignItems: "center", gap: "6px",
  border: primary ? "none" : `1px solid ${danger ? "#fca5a5" : "#e0e0e0"}`,
  background: primary ? "#2f52c4" : "#ffffff",
  color: primary ? "#ffffff" : danger ? "#dc2626" : "#525252",
});

function KeyBox({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  const [visible, setVisible] = useState(false);
  useEffect(() => { setVisible(false); }, [value]);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
      <span style={{ fontSize: "12px", fontWeight: 600, color: "#525252" }}>{label}</span>
      <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px", alignItems: "center" }}>
        <div style={{ flex: 1, height: "36px", padding: "0 11px", borderRadius: "7px", border: "1px solid #e0e0e0", background: "#f5f5f5", fontFamily: "monospace", fontSize: "12.5px", display: "flex", alignItems: "center", overflow: "hidden", whiteSpace: "nowrap" }}>
          {visible ? value : "••••••••••••••••••••••••"}
        </div>
        <button onClick={() => setVisible(!visible)} style={btn()} aria-label={visible ? "Hide connector key" : "Show connector key"}>
          {visible ? "Hide" : "Show"}
        </button>
        <button
          onClick={() => navigator.clipboard.writeText(value).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); })}
          style={{ ...btn(), width: "36px", padding: 0, justifyContent: "center", color: copied ? "#059669" : "#737373", background: copied ? "#d1fae5" : "#fff" }}
          title="Copy key"
        >
          {copied ? <Check size={14} /> : <Copy size={14} />}
        </button>
      </div>
    </div>
  );
}

export default function ConnectorsPage() {
  const [listing, setListing] = useState<Listing | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);
  const [newKey, setNewKey] = useState<NewKey | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // connector id being edited
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [search, setSearch] = useState("");
  const [sessionRejected, setSessionRejected] = useState(false);

  async function connectorFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    const response = await fetch(input, init);
    if (response.status === 401) {
      setSessionRejected(true);
      setListing(null);
      throw new Error("Your sign-in was rejected or has expired. Sign in again, then return to this tab. Your pending connector key will stay here.");
    }
    if (response.ok) setSessionRejected(false);
    return response;
  }

  async function load(silent = false) {
    if (!silent) setLoading(true);
    try {
      const res = await connectorFetch(`${API}/api/v1/connector/connectors`, { headers: authHeaders() });
      if (!res.ok) throw new Error(`Could not load connectors (${res.status})`);
      setListing(await res.json());
      setError("");
    } catch (e: any) {
      setError(e?.message || "Could not load connectors");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    const t = setInterval(() => load(true), 15000); // live status
    return () => clearInterval(t);
  }, []);

  async function createConnector() {
    if (!newName.trim()) return;
    setCreating(true);
    try {
      const res = await connectorFetch(`${API}/api/v1/connector/connectors`, {
        method: "POST", headers: authHeaders(), body: JSON.stringify({ name: newName.trim() }),
      });
      if (!res.ok) throw new Error("Could not create the Tally PC connector");
      setNewKey(await res.json());
      setNewName("");
      await load(true);
    } catch (e: any) {
      setError(e?.message || "Could not create connector");
    } finally {
      setCreating(false);
    }
  }

  async function rotate(c: Connector) {
    if (!confirm(`Issue a new key for "${c.name}"? The PC will disconnect and must be set up with the new key.`)) return;
    setBusy(c.id);
    try {
      const res = await connectorFetch(`${API}/api/v1/connector/connectors/${c.id}/rotate-key`, { method: "POST", headers: authHeaders() });
      if (!res.ok) throw new Error("Could not rotate key");
      setNewKey(await res.json());
      await load(true);
    } catch (e: any) {
      setError(e?.message || "Could not rotate key");
    } finally {
      setBusy(null);
    }
  }

  async function remove(c: Connector) {
    if (!confirm(`Delete "${c.name}"? Its ${c.clients.length} client(s) will become unassigned.`)) return;
    setBusy(c.id);
    try {
      const res = await connectorFetch(`${API}/api/v1/connector/connectors/${c.id}`, { method: "DELETE", headers: authHeaders() });
      if (!res.ok) throw new Error("Could not delete connector");
      await load(true);
    } catch (e: any) {
      setError(e?.message || "Could not delete connector");
    } finally {
      setBusy(null);
    }
  }

  function startEdit(c: Connector) {
    setEditing(c.id);
    setPicked(new Set(c.clients.map((x) => x.id)));
    setSearch("");
  }

  async function saveAssignments(c: Connector) {
    setBusy(c.id);
    try {
      const res = await connectorFetch(`${API}/api/v1/connector/connectors/${c.id}/clients`, {
        method: "PUT", headers: authHeaders(), body: JSON.stringify({ client_ids: Array.from(picked) }),
      });
      if (!res.ok) throw new Error("Could not save client assignments");
      setEditing(null);
      await load(true);
    } catch (e: any) {
      setError(e?.message || "Could not save");
    } finally {
      setBusy(null);
    }
  }

  const filteredClients = useMemo(() => {
    const all = listing?.all_clients ?? [];
    const q = search.trim().toLowerCase();
    return q ? all.filter((c) => c.name.toLowerCase().includes(q)) : all;
  }, [listing, search]);

  const unassignedCount = listing?.unassigned_clients.length ?? 0;

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar title="Tally PCs" subtitle="Manage the computers that connect Jaxfor Finance to Tally."
        actions={<TallyPairingWizard onConnected={() => void load(true)} />}
      />

      <div className={styles.stack + " " + styles.settings}>
        {error && (
          <div role="alert" style={{ display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center", padding: "10px 14px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px", fontSize: "12.5px", color: "#dc2626" }}>
            <AlertCircle size={14} /> {error}
            {sessionRejected && <>
              <a href="/login?next=%2Fsettings%2Fconnectors" target="_blank" rel="noopener noreferrer" style={{ ...btn(), textDecoration: "none" }}>Sign in again in a new tab</a>
              <button onClick={() => load()} style={btn()}>Check sign-in</button>
            </>}
          </div>
        )}

        {/* New key panel */}
        {newKey && (
          <div style={{ background: "#ecfdf5", border: "1px solid #6ee7b7", borderRadius: "12px", padding: "18px 22px", display: "flex", flexDirection: "column", gap: "12px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              <CheckCircle size={15} color="#059669" />
              <span style={{ fontSize: "13px", fontWeight: 650, color: "#065f46" }}>Credentials issued for "{newKey.name}"</span>
            </div>
            <p style={{ fontSize: "12.5px", color: "#065f46", margin: 0, lineHeight: 1.5 }}>
              <strong>Easiest:</strong> on the Tally PC, download the setup file and save it in the same folder as
              ClearbookConnector.exe, then run the exe. It connects by itself, with no key to type.
              Keep the file private; it contains the key.
            </p>
            <p style={{ fontSize: "12.5px", color: "#065f46", margin: 0 }}>This confirms the key was issued. The PC status below confirms whether it is connected.</p>
            <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px" }}>
              <button disabled={sessionRejected} onClick={() => downloadSetupFile(newKey.id, connectorFetch).catch((e: any) => setError(e.message))} style={btn(true)}>
                <Download size={13} /> Download setup file
              </button>
            </div>
            <details style={{ fontSize: "12px", color: "#065f46" }}>
              <summary style={{ cursor: "pointer" }}>Or paste the key manually</summary>
              <div style={{ marginTop: "8px" }}><KeyBox label="Connector key (shown once)" value={newKey.api_key} /></div>
            </details>
            <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", justifyContent: "flex-end" }}>
              <button onClick={() => setNewKey(null)} style={btn()}>Done</button>
            </div>
          </div>
        )}

        {/* Unassigned warning */}
        {!loading && unassignedCount > 0 && listing && listing.connectors.length > 0 && (
          <div style={{ display: "flex", gap: "8px", alignItems: "center", padding: "10px 14px", background: "#fffbeb", border: "1px solid #fcd34d", borderRadius: "8px", fontSize: "12.5px", color: "#92400e" }}>
            <AlertCircle size={14} /> {unassignedCount} compan{unassignedCount > 1 ? "ies are" : "y is"} awaiting setup. Open a company’s Tally tab to connect it when you are ready to post.
          </div>
        )}

        <section className={styles.panel} aria-labelledby="connected-pcs-heading">
          <h2 className={styles.heading} id="connected-pcs-heading"><Plug size={17} /> Your Tally PCs</h2>
          {loading && !listing ? (
            <div className={styles.detailBody} style={{ color: "#5a6b89", fontSize: "12.5px", display: "flex", gap: "8px", alignItems: "center" }}><Loader2 size={13} /> Loading…</div>
          ) : listing && listing.connectors.length === 0 ? (
            <div style={{ padding: "22px", textAlign: "center", color: "#737373", fontSize: "13px" }}>
              No computers connected yet. Choose Connect to Tally to add your first PC.
            </div>
          ) : (
            listing?.connectors.map((c) => {
              const st = STATUS[c.status] ?? STATUS.offline;
              const isEditing = editing === c.id;
              return (
                <div key={c.id} className={styles.row}>
                  <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "16px 20px", display: "flex", alignItems: "center", gap: "12px" }}>
                    <Monitor size={16} color="#2f52c4" />
                    <div className={styles.rowTitle}>
                      <div style={{ fontSize: "13.5px", fontWeight: 650, color: "#192952" }}>{c.name}</div>
                      <div className={styles.rowStatus} style={{ color: st.color }}>
                        <span style={{ width: 6, height: 6, borderRadius: "50%", background: st.color }} />
                        {st.label}
                        <span style={{ color: "#5a6b89" }}>· last seen {timeAgo(c.last_seen_at)}</span>
                      </div>
                      {c.status === "offline" && (
                        <div style={{ fontSize: 13, color: "#5a6b89" }}>
                          Check the connector tray icon. If access was rejected, use this PC’s setup file.
                        </div>
                      )}
                      {c.clients.map(cl => (
                        <div key={cl.id} style={{ fontSize: 13, color: cl.company_open === false ? "#925900" : "#435375", overflowWrap: "anywhere" }}>
                          {cl.company_open === false ? `Open the Tally company for ${cl.name} on this PC.`
                            : `${cl.name} · ${c.status === "connected" && cl.company_open ? "Company open" : "Company status unconfirmed"}`}
                        </div>
                      ))}
                    </div>
                    <span style={{ fontSize: "12px", color: "#525252" }}>{c.clients.length} client{c.clients.length === 1 ? "" : "s"}</span>
                    {!isEditing && (
                      <TallyPairingWizard connectorId={c.id} label="Connect a company" onConnected={() => void load(true)} />
                    )}
                  </div>

                  {!isEditing && (
                    <details className={styles.details}>
                      <summary>Advanced PC settings</summary>
                      <div className={styles.detailBody}>
                        <div className={styles.actions}>
                          <button onClick={() => startEdit(c)} style={btn()}>Manage assignments</button>
                          <button onClick={() => downloadSetupFile(c.id, connectorFetch).catch((e: any) => setError(e.message))} style={btn()}>
                            <Download size={12} /> Setup file
                          </button>
                          <button onClick={() => rotate(c)} disabled={busy === c.id} style={btn()}><RefreshCw size={12} /> Issue new key</button>
                          <button onClick={() => remove(c)} disabled={busy === c.id} style={btn(false, true)}><Trash2 size={12} /> Delete PC</button>
                        </div>
                        {c.clients.length > 0 && <ul aria-label="Assigned clients">
                          {c.clients.map((cl) => <li key={cl.id}>{cl.name}{cl.company_open === true ? " · Open" : cl.company_open === false ? " · Closed" : ""}</li>)}
                        </ul>}
                      </div>
                    </details>
                  )}

                  {isEditing && listing && (
                    <div style={{ padding: "16px 20px", display: "flex", flexDirection: "column", gap: "12px" }}>
                      <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px", alignItems: "center" }}>
                        <div style={{ flex: 1, position: "relative" }}>
                          <Search size={13} color="#5a6b89" style={{ position: "absolute", left: 10, top: 11 }} />
                          <input
                            value={search}
                            onChange={(e) => setSearch(e.target.value)}
                            placeholder="Search clients"
                            style={{ width: "100%", height: "34px", padding: "0 11px 0 30px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "12.5px", boxSizing: "border-box", outline: "none" }}
                          />
                        </div>
                        <button onClick={() => setPicked(new Set(listing.all_clients.map((x) => x.id)))} style={btn()}>Select all</button>
                        <button onClick={() => setPicked(new Set())} style={btn()}>Clear</button>
                      </div>
                      <div style={{ maxHeight: "320px", overflowY: "auto", border: "1px solid #e3e8f2", borderRadius: "8px" }}>
                        {filteredClients.length === 0 && <div style={{ padding: "14px", fontSize: "12.5px", color: "#5a6b89" }}>No clients match.</div>}
                        {filteredClients.map((cl) => {
                          const onOther = cl.connector_id && cl.connector_id !== c.id;
                          const otherName = onOther ? listing.connectors.find((x) => x.id === cl.connector_id)?.name : null;
                          const checked = picked.has(cl.id);
                          return (
                            <label key={cl.id} style={{ display: "flex", alignItems: "center", gap: "10px", padding: "9px 12px", borderBottom: "1px solid #f0f0f0", cursor: "pointer", fontSize: "12.5px", background: checked ? "#f5f7ff" : "#fff" }}>
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => {
                                  const next = new Set(picked);
                                  checked ? next.delete(cl.id) : next.add(cl.id);
                                  setPicked(next);
                                }}
                              />
                              <span style={{ flex: 1, color: "#192952" }}>{cl.name}</span>
                              {onOther && <span style={{ fontSize: "11px", color: "#5a6b89" }}>on {otherName}</span>}
                              {!cl.connector_id && <span style={{ fontSize: "11px", color: "#d97706" }}>unassigned</span>}
                            </label>
                          );
                        })}
                      </div>
                      <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <span style={{ fontSize: "12px", color: "#737373" }}>{picked.size} selected</span>
                        <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px" }}>
                          <button onClick={() => setEditing(null)} style={btn()}>Cancel</button>
                          <button onClick={() => saveAssignments(c)} disabled={busy === c.id} style={btn(true)}>
                            {busy === c.id ? <Loader2 size={12} /> : <CheckCircle size={12} />} Save clients
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              );
            })
          )}

          <details className={styles.details + " " + styles.row}>
            <summary>Advanced manual PC setup</summary>
            <div className={styles.detailBody + " " + styles.actions}>
              <input
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter") createConnector(); }}
                placeholder="Name this Tally PC, e.g. Office PC – Accounts"
                aria-label="Tally PC name"
                className={styles.addInput}
              />
              <button onClick={createConnector} disabled={creating || !newName.trim()} style={{ ...btn(true), opacity: creating || !newName.trim() ? 0.5 : 1 }}>
                {creating ? <Loader2 size={13} /> : <Plus size={13} />} Add Tally PC
              </button>
            </div>
          </details>
        </section>

        <details className={styles.panel + " " + styles.details}>
          <summary>Connector setup guide</summary>
          <div className={styles.detailBody}>
            <ol>
              <li>Open Tally and the company for the clients on this PC.</li>
              <li>Enable Tally Gateway Server on port 9000 (F12 → Advanced Configuration).</li>
              <li>Choose Connect to Tally above. Reuse an existing PC or choose Add a new PC for a one-time installation and pairing.</li>
              <li>Keep the PC on and Tally open during working hours; the status above shows when it is reachable.</li>
            </ol>
          </div>
        </details>
      </div>
    </div>
  );
}
