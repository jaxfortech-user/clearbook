"use client";
import { Button, buttonVariants } from "@/components/ui/button";
import { useEffect, useState } from "react";
import { Topbar } from "@/components/layout/topbar";
import { getClients, type Client } from "@/lib/api";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const blank = { name: "", kind: "customer", address: "", city: "", country: "United Arab Emirates", trn: "", email: "", phone: "", maintain_billwise: true, credit_days: 0 };
type Party = typeof blank & { id: string; version: number; sync_status: string; synced_at?: string };
async function request(path: string, options: RequestInit = {}) {
  const response = await fetch(`${API}/api/v1/parties/${path}`, { ...options, headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}`, ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }), ...options.headers } });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
  return data;
}
export default function PartiesPage() {
  const [clients, setClients] = useState<Client[]>([]), [client, setClient] = useState("");
  const [parties, setParties] = useState<Party[]>([]), [draft, setDraft] = useState({ ...blank });
  const [editing, setEditing] = useState<Party | null>(null), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{ rows: unknown[]; errors: { row: number; error: string }[]; can_import: boolean } | null>(null);
  const [replaceExisting, setReplaceExisting] = useState(false);
  useEffect(() => { getClients().then(rows => { setClients(rows); const requested = new URLSearchParams(window.location.search).get("client_id"); setClient(rows.find(c => c.id === requested)?.id ?? rows[0]?.id ?? ""); }).catch(e => setError(e.message)); }, []);
  async function reload() { if (client) setParties(await request(client)); }
  useEffect(() => {
    let active = true;
    setPreview(null); setEditing(null); setDraft({ ...blank }); setParties([]); setError("");
    if (client) request(client).then(rows => { if (active) setParties(rows); }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [client]);
  async function action(work: () => Promise<void>) { setBusy(true); setError(""); try { await work(); } catch (e) { setError(e instanceof Error ? e.message : "Operation failed"); } finally { setBusy(false); } }
  function normalized() { return { ...Object.fromEntries(Object.keys(blank).map(k => [k, draft[k as keyof typeof blank]])), trn: draft.trn || null, email: draft.email || null, phone: draft.phone || null }; }
  const fieldStyle = { border: "1px solid #d4d4d4", borderRadius: 6, padding: 9, width: "100%" };
  return <><Topbar title="Customer & Supplier Masters" subtitle="Create, review and synchronize parties for each client" /><main style={{ padding: 24, display: "grid", gap: 20 }}>
    <label>Client <select disabled={busy} value={client} onChange={e => setClient(e.target.value)}>{clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
    {error && <p role="alert" style={{ color: "#b91c1c", whiteSpace: "pre-wrap" }}>{error}</p>}
    <form onSubmit={e => { e.preventDefault(); action(async () => { if (editing) await request(`${client}/${editing.id}`, { method: "PUT", body: JSON.stringify({ ...normalized(), version: editing.version }) }); else await request(`${client}/import`, { method: "POST", body: JSON.stringify({ rows: [normalized()] }) }); setDraft({ ...blank }); setEditing(null); await reload(); }); }} style={{ background: "white", padding: 20, border: "1px solid #ddd", borderRadius: 10 }}>
      <h2>{editing ? "Edit party" : "Create party"}</h2>
      <fieldset disabled={busy || !client} style={{ border: 0, padding: 0, display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(100%, 220px),1fr))", gap: 14 }}>
        <label>Type<select style={fieldStyle} value={draft.kind} onChange={e => setDraft({ ...draft, kind: e.target.value })}><option value="customer">Customer</option><option value="supplier">Supplier</option></select></label>
        {(["name", "address", "city", "country", "trn", "email", "phone"] as const).map(key => <label key={key}>{({ name: "Legal / Tally name", address: "Address", city: "City / emirate", country: "Country", trn: "TRN (15 digits, if registered)", email: "Email", phone: "Phone" })[key]}{key === "address" ? <textarea style={fieldStyle} required value={draft[key]} onChange={e => setDraft({ ...draft, [key]: e.target.value })} /> : <input style={fieldStyle} required={["name", "city", "country"].includes(key)} maxLength={key === "trn" ? 15 : 255} type={key === "email" ? "email" : "text"} value={draft[key]} onChange={e => setDraft({ ...draft, [key]: e.target.value })} />}</label>)}
        <label>Credit period (days)<input style={fieldStyle} type="number" min={0} max={3650} value={draft.credit_days} onChange={e => setDraft({ ...draft, credit_days: Number(e.target.value) })} /></label>
        <label><input type="checkbox" checked={draft.maintain_billwise} onChange={e => setDraft({ ...draft, maintain_billwise: e.target.checked })} /> Maintain balances bill by bill</label>
        <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="submit">{busy ? "Working…" : "Save party"}</Button>{editing && <Button variant="outline" className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" onClick={() => { setEditing(null); setDraft({ ...blank }); }}>Cancel editing</Button>}
      </fieldset>
    </form>
    <section style={{ background: "white", padding: 20, border: "1px solid #ddd", borderRadius: 10 }}><h2>Import parties</h2><p>Upload a UTF-8 CSV, review all rows, then confirm. Imports are all-or-nothing; existing party names are never overwritten.</p>
      <a className={buttonVariants({ variant: "outline" })} href="/templates/party-import.csv" download>Download CSV template</a><br />
      <input disabled={busy || !client} type="file" accept=".csv" onChange={e => { const file = e.target.files?.[0]; if (!file) return; setPreview(null); action(async () => { const form = new FormData(); form.append("file", file); setPreview(await request(`${client}/import-preview`, { method: "POST", body: form })); }); e.target.value = ""; }} />
      {preview && <><p>{preview.rows.length} validated rows; {preview.errors.length} errors</p><pre style={{ maxHeight: 240, overflow: "auto" }}>{JSON.stringify(preview.errors.length ? preview.errors : preview.rows, null, 2)}</pre><Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy || !preview.can_import} onClick={() => action(async () => { await request(`${client}/import`, { method: "POST", body: JSON.stringify({ rows: preview.rows }) }); setPreview(null); await reload(); })}>Confirm import</Button></>}
    </section>
    <section><h2>Party register</h2><label><input type="checkbox" checked={replaceExisting} onChange={e => setReplaceExisting(e.target.checked)} /> Update an existing Tally ledger after reviewing its current details</label><p>Only a CA admin can synchronize. An uncertain result requires checking the existing master in Tally before retrying.</p>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table className="action-table" style={{ width: "100%", background: "white" }}><thead><tr><th>Name</th><th>Type</th><th>TRN</th><th>Tally status</th><th>Actions</th></tr></thead><tbody>{parties.map(p => <tr key={p.id}><td>{p.name}</td><td>{p.kind}</td><td>{p.trn || "—"}</td><td>{p.sync_status.replaceAll("_", " ")}</td><td><Button variant="outline" className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={() => { setEditing(p); setDraft({ ...blank, ...p, trn: p.trn || "", email: p.email || "", phone: p.phone || "" }); }}>Edit</Button> <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={() => action(async () => { await request(`${client}/${p.id}/sync?replace_existing=${replaceExisting}`, { method: "POST" }); await reload(); })}>Synchronize & verify</Button></td></tr>)}</tbody></table></div>
    </section>
  </main></>;
}
