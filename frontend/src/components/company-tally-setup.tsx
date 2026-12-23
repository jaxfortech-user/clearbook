"use client";
import { Button, buttonVariants } from "@/components/ui/button";
import { Download, ListPlus, RefreshCw } from "lucide-react";
import styles from "./setup-form.module.css";
import { parseInventoryImport } from "@/lib/inventory-import";
import { LedgerImport } from "./ledger-import";
import { AutomaticMasters } from "./automatic-masters";
import { MasterImport } from "./master-import";
import { uploadDocument } from "@/lib/api";
import { useCallback, useEffect, useState } from "react";

type Item = { name: string; unit: string; parent_group: string; batchwise?: boolean; decimal_places?: number };
const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
export function CompanyTallySetup({ clientId, mastersOnly = false }: { clientId: string; mastersOnly?: boolean }) {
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
    if (!response.ok) {
      const issue = Array.isArray(result.detail) && result.detail[0];
      throw new Error(typeof result.detail === "string" ? result.detail : issue ?
        issue.loc.join(" · ") + " — " + issue.msg : "Company setup could not be completed");
    }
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
  if (mastersOnly) return <section aria-label="Review company masters" className={styles.panel}>
    {error && <p role="alert">{error}</p>}
    {!data && busy && <p role="status">Checking the Tally connection…</p>}
    {data && !data.configured && <p>Connect this company to Tally before generating masters.</p>}
    {data?.configured && <AutomaticMasters key={clientId} busy={busy} request={request} perform={perform} load={load} />}
  </section>;
  const catalog = data?.setup?.catalog;
  const requirements = data?.requirements || [];
  const unmatchedCount = requirements.filter((row: any) => row.status !== "matched").length;
  const setupJobs = (data?.jobs || []).filter((job: any) =>
    job.payload?.kind !== "automatic_setup" && job.payload?.kind !== "ledger_import" && job.kind !== "company_opening" && job.payload?.kind !== "company_opening"
  );
  const unfinishedJobs = setupJobs.filter((job: any) => job.state !== "verified").length;
  const addMissing = () => {
    const missing = requirements.filter((row: any) => row.status === "missing");
    setItems(missing.map((row: any) => ({ name: row.name, unit: row.unit, parent_group: "" })));
    setApproved(false);
  };
  return <section className={styles.panel} aria-label="Company Tally setup">
    <h2>Company Tally setup</h2>
    {data?.configured && <AutomaticMasters key={"auto-" + clientId} busy={busy} request={request} perform={perform} load={load} />}
    {data?.configured && <details className="my-4 rounded-lg border p-4">
      <summary className="cursor-pointer font-semibold">Manual imports and ledger reports</summary>
      <MasterImport key={clientId} busy={busy} request={request} perform={perform} load={load} />
      <LedgerImport key={"chart-" + clientId} busy={busy} request={request} perform={perform} load={load}
        jobs={(data.jobs || []).filter((job: { payload?: { kind?: string } }) => job.payload?.kind === "ledger_import")} />
    </details>}
    <p>Verify the connected company and review the stock items, units and godowns available in Tally.</p>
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
      <p className={styles.hint}>Verified in Tally as <strong>{catalog.company}</strong> · {new Date(catalog.synced_at).toLocaleString()}</p>
      <dl className={styles.facts}>
        <div><dt>Stock items</dt><dd>{catalog.stock_items.length}</dd></div>
        <div><dt>Units</dt><dd>{catalog.units.length}</dd></div>
        <div><dt>Godowns</dt><dd>{catalog.godowns.length}</dd></div>
        <div><dt>Delivery and receipt tracking</dt><dd>{catalog.tracking_enabled ? "Enabled" : "Unavailable"}</dd></div>
      </dl>
      {!catalog.tracking_enabled && <p className={styles.hint}>Enable tracking in Tally before posting linked notes.</p>}
      {catalog.master_warnings?.map((warning: string) => <p key={warning} role="alert">{warning}</p>)}
      <details className={styles.reviewDetails}>
        <summary>Inventory requirements ({requirements.length}){unmatchedCount > 0 && ` · ${unmatchedCount} to review`}</summary>
        {catalog.stock_items.length === 0 && <p>Inventory is empty. Prepare items from pending documents or import a reviewed list.</p>}
        {requirements.length === 0 && <p className={styles.hint}>No inventory requirements from pending documents.</p>}
        <ul className={styles.inventoryList}>{requirements.map((row: any) => <li key={row.name + row.unit}>
          <strong>{row.name}</strong> · {row.unit} · {row.status.replaceAll("_", " ")}
          {row.tally_name && row.tally_name !== row.name ? " → " + row.tally_name : ""}
          {row.status !== "matched" && <label> Confirm an equivalent Tally item
            <select disabled={busy} defaultValue="" onChange={e => { const name = e.target.value; if (name) void perform(async () => {
              await request("/mappings", { source_name: row.name, source_unit: row.unit, tally_name: name, company_guid: catalog.company_guid }); await load();
            }); }}><option value="">Choose an equivalent item…</option>{catalog.stock_items.map((master: any) => <option key={master.name} value={master.name}>{master.name} · {master.unit}</option>)}</select>
          </label>}
        </li>)}</ul>
        <p className={styles.hint}>You can also confirm item matches on an invoice. Jaxfor Finance remembers those matches for this company. Set opening stock in Opening balances and migration.</p>
        <div className={styles.inventoryActions}>
        <a className={buttonVariants({ variant: "secondary" })} download="inventory-items.csv" href="data:text/csv;charset=utf-8,name%2Cunit%2Cparent_group%2Cbatchwise%2Cdecimal_places%0A"><Download />Download item-list template</a>
        <Button variant="outline" className="my-2 h-auto min-h-10 max-w-full whitespace-normal py-2.5" type="button" disabled={busy} onClick={addMissing}><ListPlus />Prepare missing items from documents</Button>
        </div>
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
      </details>
    </>}
    <details className={styles.reviewDetails}>
      <summary>Setup history ({setupJobs.length}){unfinishedJobs > 0 && ` · ${unfinishedJobs} to check`}</summary>
      {setupJobs.length === 0 && <p className={styles.hint}>No setup operations recorded.</p>}
      {setupJobs.map((job: any, index: number) => <details key={job.id} className={styles.reviewDetails}>
        <summary>{job.payload?.kind === "master_import" ? "Parties and inventory · " + job.payload.company : "Operation " + (index + 1)} · {job.state.replaceAll("_", " ")}</summary>
        {Object.entries(job.progress || {}).map(([key, step]: [string, any]) => <p key={key}>{key === "error" ? String(step) : key + ": " + (typeof step === "string" ? step.replaceAll("_", " ") : step?.state?.replaceAll("_", " ") || "Pending")}</p>)}
        {job.state !== "verified" && <Button variant="outline" className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={() => void perform(async () => {
          let result = await request("/jobs/" + job.id + "/resume", {});
          while (result.state === "pending") { await load(); result = await request("/jobs/" + job.id + "/resume", {}); }
          await load();
        })}>Check Tally and resume this setup</Button>}
      </details>)}
    </details>
  </section>;
}
