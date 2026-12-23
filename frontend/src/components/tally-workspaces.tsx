"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export type TallyWorkspace = { id: string; primary: boolean; connector_id: string | null;
  pc_name: string; tally_company: string | null; verified: boolean; online: boolean };
type Pc = { id: string; name: string; status: string };
export const workspacePath = (id: string) => `/api/v1/clients/${id}/tally-workspaces`;

export function TallyWorkspaces({ clientId }: { clientId: string }) {
  const [rows, setRows] = useState<TallyWorkspace[]>([]);
  const [pcs, setPcs] = useState<Pc[]>([]);
  const [pc, setPc] = useState(""), [name, setName] = useState("");
  const [busy, setBusy] = useState(false), [message, setMessage] = useState("");
  async function load() {
    const [workspaces, connectors] = await Promise.all([
      api.get<TallyWorkspace[]>(workspacePath(clientId)),
      api.get<{ connectors: Pc[] }>("/api/v1/connector/connectors")
    ]);
    setRows(workspaces); setPcs(connectors.connectors);
  }
  useEffect(() => { setRows([]); setPc(""); setName(""); setMessage("");
    void load().catch(e => setMessage(e.message)); }, [clientId]); // eslint-disable-line react-hooks/exhaustive-deps
  async function add() {
    setBusy(true); setMessage("");
    try {
      const result = await api.post<{ sync: { added: number } }>(workspacePath(clientId),
        { connector_id: pc, tally_company: name.trim() });
      setMessage(`PC connected. ${result.sync.added} shared documents copied for review.`);
      setPc(""); setName(""); await load();
    } catch (e) { setMessage(e instanceof Error ? e.message : "Could not connect the PC."); }
    finally { setBusy(false); }
  }
  return <section className="my-4 rounded-lg border p-4" aria-label="Tally PCs for this company">
    <h2 className="font-semibold">Tally PCs for this company</h2>
    <p>Each PC has its own Tally setup, approvals and posting history. Upload documents to the shared company once.</p>
    <ul>{rows.map(row => <li key={row.id}>{row.pc_name} · {row.tally_company || "Company not configured"}
      {row.primary && " · Primary"} · {row.verified ? "Verified" : "Setup required"}</li>)}</ul>
    <div className="my-3 flex flex-wrap gap-2">
      <select aria-label="Additional Tally PC" value={pc} onChange={e => setPc(e.target.value)} className="rounded border p-2">
        <option value="">Select connected PC</option>
        {pcs.filter(p => !rows.some(r => r.connector_id === p.id)).map(p =>
          <option key={p.id} value={p.id}>{p.name} · {p.status}</option>)}
      </select>
      <input aria-label="Tally company name on additional PC" placeholder="Exact company name in Tally"
        value={name} onChange={e => setName(e.target.value)} className="rounded border p-2" />
      <button className="rounded border px-3" disabled={busy || !pc || !name.trim()} onClick={() => void add()}>
        Connect additional PC</button>
    </div>
    <p>Set up each PC first in Settings → Tally PCs. Assign and verify the primary company before adding another. The company name must match the shared company or primary Tally name.</p>
    {message && <p role="status">{message}</p>}
  </section>;
}
