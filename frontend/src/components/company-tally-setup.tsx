"use client";
import { Button, buttonVariants } from "@/components/ui/button";
import { Download, ListPlus, RefreshCw } from "lucide-react";
import styles from "./setup-form.module.css";
import { parseInventoryImport } from "@/lib/inventory-import";
import { uploadDocument } from "@/lib/api";
import { useCallback, useEffect, useState } from "react";

type Item = { name: string; unit: string; parent_group: string; batchwise?: boolean; decimal_places?: number };
const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
export function CompanyTallySetup({ clientId }: { clientId: string }) {
  const [data, setData] = useState<any>(null);
  const [items, setItems] = useState<Item[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [identity, setIdentity] = useState<any>(null);
  const [message, setMessage] = useState("");
  const [approved, setApproved] = useState(false);
  const [openingSource, setOpeningSource] = useState("");
  const [openingRows, setOpeningRows] = useState<any[]>([]);
  const [openingApproved, setOpeningApproved] = useState(false);
  const request = useCallback(async (path: string, body?: unknown) => {
    const response = await fetch(api + "/api/v1/clients/" + clientId + "/tally-setup" + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "Bearer " + localStorage.getItem("clearbook_token"), "Content-Type": "application/json" },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Company setup could not be completed");
    return result;
  }, [clientId]);
  const load = useCallback(async () => { const result = await request(""); setData(result); return result; }, [request]);
  useEffect(() => {
    let active = true;
    setData(null); setItems([]); setApproved(false); setOpeningSource(""); setOpeningRows([]); setOpeningApproved(false);
    const discover = async (force = false) => {
      setBusy(true); setError("");
      try {
        let result = await request("");
        const checked = Date.parse(result.setup?.checked_at || "");
        if (result.configured && (force || !Number.isFinite(checked) || Date.now() - checked > 300000)) {
          await request("/refresh", {}); result = await request("");
        }
        if (active) setData(result);
      } catch (e) { if (active) setError(e instanceof Error ? e.message : "Company discovery failed"); }
      finally { if (active) setBusy(false); }
    };
    void discover();
    const settingsSaved = (event: Event) => {
      if ((event as CustomEvent).detail?.clientId === clientId) { setData(null); setApproved(false); void discover(true); }
    };
    window.addEventListener("clearbook:tally-settings-saved", settingsSaved);
    return () => { active = false; window.removeEventListener("clearbook:tally-settings-saved", settingsSaved); };
  }, [request, clientId]);
  async function perform(action: () => Promise<void>) {
    setBusy(true); setError(""); setMessage("");
    try { await action(); } catch (e) { setError(e instanceof Error ? e.message : "Company setup failed"); }
    finally { setBusy(false); }
  }
  const catalog = data?.setup?.catalog;
  const addMissing = () => {
    const missing = (data?.requirements || []).filter((row: any) => row.status === "missing");
    setItems(missing.map((row: any) => ({ name: row.name, unit: row.unit, parent_group: "" })));
    setApproved(false);
  };
  return <section className={styles.panel} style={{ marginTop: 16 }} aria-label="Company Tally setup">
    <h2>Company Tally setup</h2>
    <p>Verify this company, review inventory requirements together, then approve any missing masters. Opening quantities belong to the integrated company cutover plan; creating items does not create stock.</p>
    <Button className="my-4 h-auto min-h-10 max-w-full whitespace-normal py-2.5" type="button" disabled={busy} onClick={() => void perform(async () => {
      await request("/refresh", {}); await load(); setApproved(false);
      setMessage("Company identity and live inventory checked.");
    })}><RefreshCw className={busy ? "animate-spin" : ""} />{busy ? "Working…" : "Read company setup from Tally"}</Button>
    {error && <p role="alert" style={{ color: "#b91c1c" }}>{error}</p>}
    {message && <p role="status">{message}</p>}
    {error && <Button variant="outline" className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={() => void perform(async () => { setIdentity(await request("/identity")); })}>Inspect connected company identity</Button>}
    {identity && <div><p>Connected: {identity.company} · {identity.company_guid}. Previously verified: {identity.previous_guid || "none"}.</p>
      <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={() => void perform(async () => {
        await request("/reconnect", { previous_guid: identity.previous_guid || "", company_guid: identity.company_guid });
        setIdentity(null); await load();
      })}>Confirm this company identity and reconnect</Button></div>}
    {catalog && <>
      <p>Verified company: <strong>{catalog.company}</strong> · {catalog.stock_items.length} items · {catalog.units.length} units · {catalog.godowns.length} godowns. Checked {new Date(catalog.synced_at).toLocaleString()}.</p>
      <p>Delivery/receipt tracking: {catalog.tracking_enabled ? "enabled" : "not enabled — enable it in the Tally company before linked-note posting"}.</p>
      {catalog.master_warnings?.map((warning: string) => <p key={warning} role="alert">{warning}</p>)}
      {catalog.stock_items.length === 0 && <p>Inventory is empty. Prepare masters from the pending documents or import a reviewed inventory list below.</p>}
      <h3>Requirements from pending documents</h3>
      <ul>{data.requirements.map((row: any) => <li key={row.name + row.unit}>{row.name} · {row.unit} · {row.status.replaceAll("_", " ")} {row.tally_name ? "→ " + row.tally_name : ""}
        {row.status !== "matched" && <label> Confirm an equivalent Tally item
          <select disabled={busy} defaultValue="" onChange={e => { const name = e.target.value; if (name) void perform(async () => {
            await request("/mappings", { source_name: row.name, source_unit: row.unit, tally_name: name, company_guid: catalog.company_guid }); await load();
          }); }}><option value="">Choose an equivalent item…</option>{catalog.stock_items.map((master: any) => <option key={master.name} value={master.name}>{master.name} · {master.unit}</option>)}</select>
        </label>}
      </li>)}</ul>
      <p>Use the Inventory matching section on an invoice to confirm an equivalent existing item. Those choices are remembered for this company.</p>
      <p className="my-3"><a className={buttonVariants({ variant: "secondary" })} download="inventory-items.csv" href="data:text/csv;charset=utf-8,name%2Cunit%2Cparent_group%2Cbatchwise%2Cdecimal_places%0A"><Download />Download item-list template</a></p>
      <Button variant="outline" className="my-2 h-auto min-h-10 max-w-full whitespace-normal py-2.5" type="button" disabled={busy} onClick={addMissing}><ListPlus />Prepare missing items from documents</Button>
      <label style={{ display: "block", marginTop: 12 }}>Import a reviewed item list (CSV columns: name, unit, parent_group)
        <input type="file" accept=".csv,.json" disabled={busy} onChange={e => void perform(async () => {
          const file = e.target.files?.[0]; if (!file) return;
          const value = parseInventoryImport(await file.text());
          if (!Array.isArray(value) || !value.length || value.length > 500 || value.some(row => typeof row.name !== "string" || typeof row.unit !== "string" || typeof row.parent_group !== "string")) throw new Error("Provide up to 500 items with name, unit and parent_group.");
          setItems(value.map(row => ({ name: row.name, unit: row.unit, parent_group: row.parent_group, batchwise: row.batchwise === true || String(row.batchwise).toLowerCase() === "true", decimal_places: Number(row.decimal_places ?? 6) }))); setApproved(false);
        })} />
      </label>
      {!!items.length && <fieldset disabled={busy}>
        <legend>Review proposed master creation</legend>
        {items.map((item, index) => <div key={index} style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(100%, 160px),1fr))", gap: 8, marginBottom: 10 }}>
          <label>Item name<input value={item.name} onChange={e => { setItems(items.map((row, i) => i === index ? { ...row, name: e.target.value } : row)); setApproved(false); }} /></label>
          <label>Simple unit<input value={item.unit} onChange={e => { setItems(items.map((row, i) => i === index ? { ...row, unit: e.target.value } : row)); setApproved(false); }} /></label>
          <label>Stock group<select value={item.parent_group} onChange={e => { setItems(items.map((row, i) => i === index ? { ...row, parent_group: e.target.value } : row)); setApproved(false); }}><option value="">Choose group…</option>{catalog.stock_groups.map((name: string) => <option key={name} value={name}>{name === "Primary" ? "Primary (Tally built-in root)" : name}</option>)}</select></label>
          <label>Decimal places for a missing unit<select value={item.decimal_places ?? 6} onChange={e => { setItems(items.map((row, i) => i === index ? { ...row, decimal_places: Number(e.target.value) } : row)); setApproved(false); }}>{[0,1,2,3,4,5,6].map(value => <option key={value}>{value}</option>)}</select></label>
          <label><input type="checkbox" checked={item.batchwise === true} onChange={e => { setItems(items.map((row, i) => i === index ? { ...row, batchwise: e.target.checked } : row)); setApproved(false); }} /> Track batches for this item</label>
        </div>)}
        <label><input type="checkbox" checked={approved} onChange={e => setApproved(e.target.checked)} /> I reviewed the names, simple units and their precision, stock groups and batch settings and approve creating missing masters in {catalog.company}.</label>
        <p><Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={!approved || items.some(row => !row.name.trim() || !row.unit.trim() || !row.parent_group) || !!catalog.master_warnings?.length} onClick={() => void perform(async () => {
          let job = await request("/approve", { company_guid: catalog.company_guid, items });
          while (job.state === "pending") {
            await load();
            job = await request("/jobs/" + job.id + "/resume", {});
          }
          await load(); setApproved(false);
          setMessage(job.state === "verified" ? "All approved masters verified in Tally." : "Setup needs attention. Review and resume the recorded operation below.");
        })}>Create approved setup and verify</Button></p>
      </fieldset>}
    </>}
    <h3>Setup operation history</h3>
    {(data?.jobs || []).filter((job: any) => job.kind !== "company_opening" && job.payload?.kind !== "company_opening").map((job: any) => <div key={job.id} style={{ borderTop: "1px solid #e2e8f0", padding: 10 }}>
      <strong>{job.state.replaceAll("_", " ")}</strong>
      {Object.entries(job.progress || {}).map(([key, step]: [string, any]) => <p key={key}>{key === "error" ? String(step) : key + ": " + (typeof step === "string" ? step.replaceAll("_", " ") : step?.state?.replaceAll("_", " ") || "Pending")}</p>)}
      {job.state !== "verified" && <Button variant="outline" className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={() => void perform(async () => {
        let result = await request("/jobs/" + job.id + "/resume", {});
        while (result.state === "pending") { await load(); result = await request("/jobs/" + job.id + "/resume", {}); }
        await load();
      })}>Check Tally and resume this setup</Button>}
    </div>)}
    <p>Opening quantities are imported with the trial balance and outstanding bills in the company Opening balances and migration panel.</p>
  </section>;
}
