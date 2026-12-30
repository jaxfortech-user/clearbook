"use client";

import { useEffect, useMemo, useRef, useState, type ComponentProps } from "react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { MasterImport } from "./master-import";
import { CompanyPolicy } from "./company-policy";
import { AutomationAuthorization } from "./automation-authorization";

type Props = Pick<ComponentProps<typeof MasterImport>, "busy" | "request" | "perform" | "load">;
type Proof = {file:string;field:string;value:unknown;text?:string;page?:number;confidence?:number};
function SourceProof({rows}:{rows?:Proof[]}) {
  return <details className="ml-6 text-xs"><summary>Selection evidence ({rows?.length ?? 0})</summary>
    {!rows?.length && <p>No field evidence available. Check the source before selecting.</p>}
    {rows?.map((e,i)=><p key={i}>{e.file} {e.page ? "p. "+e.page : ""} · {e.field} · {String(e.value ?? "")}
      {e.confidence!=null && " · "+e.confidence+"/100"} {e.text && <q>{e.text}</q>}</p>)}
  </details>;
}
type Decision = { purpose?:string; selected?:boolean; review_reasons?:string[]; source_count?:number; evidence_score?:number|null };
type WarehouseChoice = {source:string; target:string; create:boolean};
type Warehouse = Filled & {source:string; files:string[]; target:string; conflict:boolean; can_create:boolean; choice?:WarehouseChoice;
  suggestion?:string; match_method?:"saved"|"exact"|"similar"};
function DecisionSummary({row}:{row:Decision}) {
  return <div className="ml-6 text-xs">
    {!!row.source_count && <p className="text-slate-600">{row.source_count} supporting document{row.source_count===1?"":"s"}
      {row.evidence_score!=null && " · Average best field evidence "+row.evidence_score+"/100"}</p>}
    {!row.selected && row.review_reasons?.map(reason=><p key={reason} className="mt-1 text-amber-800">{reason}</p>)}
  </div>;
}
type Filled = { prefilled?:{reason:string;files:string[]} };
type Party = Decision & { evidence?:Proof[];
  invoices?: { id: string; file: string }[];
  confidence: number; sources: string[]; missing: string[];
  data: { name: string; kind: string; address: string; city: string; country: string; trn?: string | null;
    phone?: string | null; email?: string | null; credit_days: number; maintain_billwise: boolean };
  source: string; saved: boolean; existing: boolean; conflict: boolean; selected?: boolean;
};
type Item = Decision & Filled & { evidence?:Proof[];
  warehouses?:{name:string;verified:boolean}[]; batches?:{name:string;verified:boolean}[];
  confidence: number; reason: string; sources?: string[];
  name: string; unit: string; decimal_places: number; parent_group: string; batchwise: boolean;
  source: string; existing: boolean; selected?: boolean;
  match_candidates?: {name:string;unit:string;confidence:number;reasons:string[];compatible:boolean}[];
};
type Ledger = Decision & Filled & { automation_eligible?:boolean; evidence?:Proof[]; name: string; group: string; selected: boolean; source: string; action: string; note: string; confidence: number };
type Work = { id: string; state: string; message?: string; updated: string };
type Status = { master_discovery?: Work; master_setup?: Work; autonomous_setup?:Work };
type Preview = {
  readiness_impact?: {masters:number; documents:string[]; unresolved_required:string[]};
  impact?: {scope:string;files:string[]};
  review_key: string;
  masters: { company: string; rows: Party["data"][]; items: Item[]; units: string[]; groups: string[];
    existing_parties: string[]; existing_items: string[]; warehouses?:WarehouseChoice[] };
  ledgers?: { rows: Ledger[] };
};
const active = (job?: Work) => !!job && ["queued", "retry", "running"].includes(job.state);
type Readiness = {mode:string; identity_verified:boolean; can_execute:boolean;
  counts:Record<string,number>; questions:{id:string;label:string;prompt:string;reasons:string[];sources:string[]}[]};
type Proposal = {
  readiness?:Readiness;
  source_versions: Record<string,string>; client_id: string;
  generation_key: string; company: string; company_guid: string; documents: number;
  parties: Party[]; items: Item[]; ledgers: Ledger[]; warnings: string[];
  warehouses?:Warehouse[]; godowns?:string[]; stock_groups?:string[];
  exceptions?:{kind:"source"|"items"|"parties"|"ledgers"|"warehouses"; index?:number; message:string}[];
};

function chart(rows: Ledger[]) {
  const quote = (s: string) => '"' + s.replaceAll('"', '""') + '"';
  return ["Ledger name,Group,Opening AED,Bill-wise", ...rows.map(r =>
    [r.name, r.group, "0", ["Sundry Debtors", "Sundry Creditors"].includes(r.group) ? "Yes" : "No"].map(quote).join(",")
  )].join("\r\n");
}

export function AutomaticMasters(props: Props) {
  const { busy, perform, request, load } = props;
  const [plan, setPlan] = useState<Proposal>();
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [status, setStatus] = useState<Status>({});
  const [pollError, setPollError] = useState("");
  const seen = useRef("");
  const lastSetup = useRef("");
  const setup = status.master_setup;
  const discovery = status.master_discovery;
  const running = active(setup);
  const hasPlan = !!plan;
  const discovering = active(discovery);
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await request("/automation", undefined) as Status;
        if (stopped) return;
        setStatus(next);
        setPollError("");
        const job = next.master_setup;
        if (job && !active(job) && lastSetup.current !== job.updated) {
          lastSetup.current = job.updated;
          await load();
        }
        const found = next.master_discovery;
        if (!stopped && !busy && !hasPlan && !active(job) && found?.state === "done" && found.updated !== seen.current) {
          seen.current = found.updated;
          const result = await request("/generate-masters", {}) as Proposal;
          if (!stopped) setPlan(result);
        }
      } catch (e) {
        if (!stopped) setPollError(e instanceof Error ? e.message : "Cannot read setup status.");
      } finally {
        if (!stopped) timer = setTimeout(poll, running || discovering ? 4000 : 20000);
      }
    }
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [request, load, running, discovering, busy, hasPlan]);
  const selection = useMemo(() => {
    const parties = plan?.parties.filter(p => p.selected).map(p => p.data) ?? [];
    const items = plan?.items.filter(i => i.selected).map(({ name, unit, decimal_places, parent_group, batchwise }) =>
      ({ name, unit, decimal_places, parent_group, batchwise })) ?? [];
    const ledgers = plan?.ledgers.filter(r => r.selected) ?? [];
    const warehouses = plan?.warehouses?.flatMap(w=>w.choice?[w.choice]:[]) ?? [];
    return { parties, items, ledgers, warehouses, body: { unified: true, generation_key: plan?.generation_key,
      ...(warehouses.length ? {warehouses}:{}),
      parties, items, ledger_csv: ledgers.length ? chart(ledgers) : null } };
  }, [plan]);
  const { parties, items, ledgers } = selection;
  const count = parties.length + items.length + ledgers.length + selection.warehouses.length;
  const pending = plan?.exceptions?.filter(({kind,index})=>{
    if (index == null || kind === "source") return true;
    return kind === "warehouses" ? !plan.warehouses?.[index]?.choice : !plan[kind][index]?.selected;
  }).map(e=>e.message) ?? plan?.warnings ?? [];
  const staged = (plan?.exceptions?.length ?? pending.length) - pending.length;
  const [retry, setRetry] = useState(0);
  const [stockGroup, setStockGroup] = useState("");
  const [mappingChoices, setMappingChoices] = useState<Record<string,string>>({});
  useEffect(() => {
    if (!count || running || discovering || busy || preview || error) return;
    let cancelled = false;
    // Preview never includes a review key. Only an explicit approval can queue work.
    const timer = setTimeout(async () => {
      try {
        const result = await request("/generated-import", selection.body) as Preview;
        if (!cancelled) setPreview(result);
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : "Could not check the selection.");
      }
    }, 750);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [selection, request, count, running, discovering, busy, preview, error, retry]);

  function edit(fields: Partial<Proposal>) {
    if (plan) setPlan({ ...plan, ...fields });
    setPreview(undefined);
    setError("");
  }
  const run: Props["perform"] = action => perform(async () => {
    setError("");
    try { await action(); }
    catch (e) { setError(e instanceof Error ? e.message : "Unable to review masters."); }
  });
  // One company question: goods with no group yet, whose name, unit and quantities are otherwise clear.
  const ungrouped = (plan?.items ?? []).filter(i => !i.existing && !i.selected && i.confidence >= 65 && i.parent_group.trim().toLowerCase() === "primary"
    && !i.match_candidates?.length && !i.warehouses?.some(w => !w.verified && !selection.warehouses.some(v => v.source === w.name)));
  function groupAll(name: string) {
    if (!plan) return;
    // Reuse the spelling Tally already has.
    const group = plan.stock_groups?.find(g => g.toLowerCase() === name.toLowerCase()) ?? name;
    edit({ items: plan.items.map(i => ungrouped.includes(i) ? { ...i, parent_group: group, selected: true, reason: "Chosen for this company" } : i) });
  }
  function generate() {
    void run(async () => {
      setPreview(undefined);
      seen.current = discovery?.updated || "";
      setPlan(undefined);
      setMessage("Reading Tally and checking company documents…");
      try { setPlan(await request("/generate-masters", {}) as Proposal); }
      finally { setMessage(""); }
    });
  }

  function submit() {
    if (!plan || !preview?.review_key || busy || running || discovering) return;
    void run(async () => {
      const result = await request("/generated-import", { ...selection.body, review_key: preview.review_key });
      setStatus({ ...status, master_setup: result as Work });
      setPreview(undefined);
      setPlan(undefined);
      setMappingChoices({});
    });
  }

  return <section className="my-4 rounded-xl border border-blue-200 bg-blue-50/40 p-4">
    <Button type="button" className="h-auto max-w-full whitespace-normal" disabled={busy || running} onClick={generate}>
      Generate Accounting Masters Automatically
    </Button>
    <p>Compare Tally with extracted invoices, saved parties, bank statements and pending stock entries for this client. Generation makes no changes. New accounts start at zero.</p>
    {message && <p role="status">{message}</p>}
    {pollError && <p role="alert">{pollError}</p>}
    {status.autonomous_setup && <p role="status">Automatic setup ? {status.autonomous_setup.state.replaceAll("_"," ")} ? {status.autonomous_setup.message}</p>}
    {discovery && !plan && <p>Document discovery · {discovery.state.replaceAll("_", " ")} · {discovery.message}</p>}
    {setup && <div role={setup.state === "needs_attention" ? "alert" : "status"}>
      <strong>Approved setup · {setup.state.replaceAll("_", " ")}</strong> {setup.message}
      {running && <p>Background verification continues if you close this page.</p>}
      {setup.state === "done" && <p><a className="underline" href="/review">Open Accounting Review</a></p>}
      {setup.state === "needs_attention" && <Button type="button" disabled={busy} onClick={() => void run(async () => {
        const result = await request("/automation/" + setup.id + "/retry", {}) as Work;
        setStatus({ ...status, master_setup: result });
      })}>Recheck and resume</Button>}
    </div>}
    {plan && <>
      <CompanyPolicy key={plan.client_id+":"+plan.generation_key} client={plan.client_id} onSaved={generate}/>
      {plan.readiness && <section className="my-3 rounded-lg border bg-white p-3" aria-label="Company readiness">
        <h3 className="font-semibold">Company setup &middot; {plan.readiness.mode === "partial" ? "Partially configured" : plan.readiness.mode}</h3>
        <p>{plan.readiness.counts.required ?? 0} required &middot; {plan.readiness.counts.recommended ?? 0} recommended &middot; {plan.readiness.counts.optional ?? 0} optional</p>
        {!plan.readiness.can_execute && <p role="alert">Verify the connected company and its master catalog before approval.</p>}
        {!!plan.readiness.questions.length && <details open><summary>Questions requiring attention ({plan.readiness.questions.length})</summary>
          <ul className="list-disc pl-5">{plan.readiness.questions.map(q=><li key={q.id}>
            <strong>{q.label}</strong> &middot; {q.prompt} {q.reasons.join(" ")}
          </li>)}</ul></details>}
        {!plan.readiness.questions.length && <p>No required setup questions were identified in this proposal.</p>}
      </section>}
      <AutomationAuthorization key={plan.client_id} client={plan.client_id} generation={plan.generation_key}
        names={plan.ledgers.filter(l=>l.selected && l.automation_eligible).map(l=>l.name)}/>
      <strong>{plan.company}</strong> · {plan.documents} documents
      <div className="break-all text-xs">Tally company ID · {plan.company_guid}</div>
      {staged > 0 && <p role="status">{staged} {staged===1?"decision":"decisions"} selected for verification. Approval and Tally readback are still pending.</p>}
      {pending.length > 0 && <details className="my-3 rounded-lg bg-amber-50 p-3" open>
        <summary>Check {pending.length} {pending.length === 1 ? "exception" : "exceptions"}</summary>
        <ul className="max-h-40 list-disc overflow-auto pl-5">{pending.map((w,i) => <li key={i}>{w}</li>)}</ul>
      </details>}
      <p>Suggested selections are checked automatically. Review the exceptions and adjust any selection before approval. Unchecked masters will be skipped.</p>
      <p role="status"><strong>{parties.length} parties · {items.length} stock items · {ledgers.length} ledgers selected</strong></p>
      {!pending.length && !!count && <p role="status">Everything your documents need is filled in. Check the list, then approve once.</p>}
      <fieldset disabled={busy}>
        <legend>Customers and suppliers · {parties.length} of {plan.parties.length} selected</legend>
        {!plan.parties.length && <p>Save parties or extract invoices with a confirmed customer or supplier side to generate party details.</p>}
        <div className="max-h-72 divide-y overflow-auto">{plan.parties.map((p, index) => {
          const change = (values: Partial<Party>) => edit({ parties: plan.parties.map((v, i) => i === index ? { ...p, ...values } : v) });
          return <div key={index} className="py-2">
            <label><input type="checkbox" checked={!!p.selected} disabled={p.conflict}
              onChange={e => change({ selected: e.target.checked })} />
              {p.data.name} · {p.data.kind} · {p.conflict ? "Conflict" : p.existing ? "In Tally" : "New"} · {p.confidence}/100 · {p.data.trn || "No TRN"}</label>
            <DecisionSummary row={p}/><SourceProof rows={p.evidence}/>
            <div className="ml-6 text-xs">{p.sources.join(", ") || p.source}{p.missing.length > 0 && " · Check " + p.missing.join(", ")}</div>
            {!p.saved && p.invoices?.map(invoice => <details key={invoice.id} className="ml-6 my-2 text-sm">
              <summary>Correct identity on {invoice.file}</summary>
              <form className="mt-2 grid gap-3" onSubmit={event => {
                event.preventDefault();
                const fields = new FormData(event.currentTarget);
                const prefix = p.data.kind === "supplier" ? "vendor" : "buyer";
                void run(async () => {
                  await api.put(`/api/v1/documents/${invoice.id}/corrections`, {
                    expected_updated_at: plan.source_versions[invoice.id], expected_client_id: plan.client_id,
                    fields: { [prefix+"_name"]: fields.get("party"), [prefix+"_trn"]: fields.get("trn") }
                  });
                  setPreview(undefined); setPlan(undefined); seen.current = "";
                  setMessage("Source saved. Refresh master suggestions after preparation finishes.");
                });
              }}>
                <a className="underline" href={`/documents/${invoice.id}`} target="_blank" rel="noreferrer">Check original invoice</a>
                <label>Legal name <input className="border p-2" name="party" required maxLength={255} defaultValue={p.data.name}/></label>
                <label>TRN <input className="border p-2" name="trn" required pattern="[0-9]{15}" defaultValue={p.data.trn || ""}/></label>
                <p>Save only after checking the invoice. This replaces its unposted draft and refreshes suggestions. Unsaved selections will reset.</p>
                <Button type="submit" disabled={busy || running || discovering}>Save source correction</Button>
              </form>
            </details>)}
            {p.selected && !p.saved && <details open={p.missing.length > 0}><summary>Edit party details</summary><div className="mt-2 grid gap-2 sm:grid-cols-3">
              {(["address", "city", "country", "email", "phone"] as const).map(field => <label key={field}>{field}
                <input value={p.data[field] ?? ""} onChange={e => change({ data: { ...p.data, [field]: e.target.value || (field === "email" || field === "phone" ? null : "") } })} />
              </label>)}
              <label>Credit days<input type="number" min={0} max={3650} value={p.data.credit_days}
                onChange={e => change({ data: { ...p.data, credit_days: Number(e.target.value) } })} /></label>
              <span>TRN · {p.data.trn || "Not identified"}</span>
            </div></details>}
          </div>;
        })}</div>
      </fieldset>
      <fieldset disabled={busy}>
        <legend>Inventory · {items.length} of {plan.items.length} selected</legend>
        {!!plan.warehouses?.length && <section className="mb-4 rounded-lg border p-3">
          <h3 className="font-semibold">Warehouses · {selection.warehouses.length} changes selected</h3>
          {plan.warehouses.map((w,i)=><div key={w.source} className="py-2">
            <strong>{w.source}</strong> · {w.files.join(", ")}
            {w.conflict?<p>Conflicting warehouse names or mappings. Review in Tally Setup.</p>:
              w.target?<p>Verified in Tally · {w.target} · {w.match_method==="saved"?"Saved company mapping":"Exact name"}</p>:
              <label className="block">Match warehouse <select aria-label={"Match warehouse "+w.source}
                value={w.choice?.create?"create":w.choice?"map:"+w.choice.target:""}
                onChange={e=>{
                  const value=e.target.value;
                  const choice=value?{source:w.source,create:value==="create",target:value==="create"?w.source:value.slice(4)}:undefined;
                  edit({warehouses:plan.warehouses!.map((v,j)=>i===j?{...w,choice}:v),
                    items:plan.items.map(item=>item.warehouses?.some(place=>place.name===w.source && !place.verified)
                      ? {...item,selected:false}:item)});
                }}>
                <option value="">Skip for now</option>
                {plan.godowns?.map(g=><option key={g} value={"map:"+g}>Use {g}{w.suggestion===g?" · Similar name, verify location":""}</option>)}
                {w.can_create&&<option value="create">Create {w.source} under Primary</option>}
              </select></label>}
            {w.prefilled&&w.choice&&<p className="text-emerald-800">Filled in for you. {w.prefilled.reason} Check it before approval.</p>}
          </div>)}
        </section>}

        {plan.items.some(item => !item.existing) && <p className="mb-2 text-sm">Review suggested groups and units before approval. Unchecked items stay out of Tally. You can edit their settings before selecting them.</p>}
        {ungrouped.length > 1 && <section className="mb-4 rounded-lg border border-amber-300 bg-amber-50 p-3" aria-label="Stock group">
          <h3 className="font-semibold">What kind of goods are these {ungrouped.length} items?</h3>
          <p>Tally keeps similar goods together under a stock group, such as Kitchenware or Spare parts. Answer once for all of them. You can still change one item below.</p>
          <label className="block">Stock group for all {ungrouped.length} items <input list="company-stock-groups" maxLength={100} value={stockGroup}
            onChange={e => setStockGroup(e.target.value)} /></label>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button type="button" disabled={!stockGroup.trim()} onClick={() => groupAll(stockGroup.trim())}>Use this group for all {ungrouped.length}</Button>
            <Button type="button" variant="outline" onClick={() => groupAll("Primary")}>Keep them without a group</Button></div>
        </section>}
        {!plan.items.length && <p>Extract item invoices with quantities and units or prepare stock vouchers to suggest items.</p>}
        <datalist id="company-stock-groups">{plan.stock_groups?.map(g=><option key={g} value={g}/>)}</datalist>
        <div className="max-h-72 divide-y overflow-auto">{plan.items.map((item, index) => {
          const missingWarehouse = item.warehouses?.some(w=>!w.verified && !selection.warehouses.some(v=>v.source===w.name));
          const change = (values: Partial<Item>) => edit({ items: plan.items.map((v, i) => i === index ? { ...item, ...values } : v) });
          return <div key={index} className="py-2">
            <label><input type="checkbox" checked={!!item.selected} disabled={!!missingWarehouse || !item.parent_group.trim() || (item.existing && item.decimal_places == null)}
              onChange={e => change({ selected: e.target.checked })} />
              {item.name} · {item.unit} · {item.parent_group} · Selection confidence {item.confidence}/100 · {item.reason}</label>
            <DecisionSummary row={item}/>
            {item.prefilled&&item.selected&&<p className="ml-6 text-sm text-emerald-800">Filled in for you. {item.prefilled.reason} Check it before approval.</p>}
            <div className="ml-6 text-sm">
              {item.warehouses?.map(w=><p key={w.name}>Warehouse · {w.name} · {w.verified?"Found in Tally":selection.warehouses.some(v=>v.source===w.name)?"Included for verification":"Match or approve this warehouse first"}</p>)}
              {item.batches?.map(b=><p key={b.name}>Batch · {b.name} · {b.verified?"Found for this item in Tally":"Check at allocation"}</p>)}
            </div>
            <SourceProof rows={item.evidence}/>
            <div className="ml-6 text-xs">{item.sources?.join(", ") || item.source}</div>
            {!!item.match_candidates?.length&&<div className="ml-6 my-2 rounded border border-amber-200 bg-amber-50 p-2 text-sm">
              <strong>Possible matches in this Tally company</strong>
              {item.match_candidates.map(candidate=><p key={candidate.name}>
                {candidate.name} · {candidate.unit} · {candidate.confidence}/100 · {candidate.reasons.join("; ")}
              </p>)}
              <label>Confirm item mapping <select value={mappingChoices[item.name]||""} onChange={e=>setMappingChoices(old=>({...old,[item.name]:e.target.value}))}>
                <option value="">Choose after checking the source</option>
                {item.match_candidates.filter(candidate=>candidate.compatible).map(candidate=><option key={candidate.name} value={candidate.name}>{candidate.name} · {candidate.unit}</option>)}
              </select></label>
              <Button type="button" variant="outline" disabled={busy||running||discovering||!mappingChoices[item.name]} onClick={()=>void run(async()=>{
                const target=item.match_candidates!.find(candidate=>candidate.name===mappingChoices[item.name]);
                if(!target||!target.compatible)throw new Error("Choose a Tally item with a compatible unit.");
                await request("/mappings",{source_name:item.name,source_unit:item.unit,tally_name:target.name,company_guid:plan!.company_guid});
                setPreview(undefined);setMappingChoices({});
                setPlan(await request("/generate-masters",{}) as Proposal);
                setMessage(`Verified mapping saved for ${item.name}. Master suggestions refreshed.`);
              })}>Save verified mapping</Button>
              <small className="block">This saves a company-specific alias after your confirmation. It does not create or post a voucher.</small>
            </div>}
            {!item.existing && <details><summary>Edit inventory settings</summary><div className="mt-2 grid gap-2 sm:grid-cols-3">
              <label>Stock group<input list="company-stock-groups" value={item.parent_group}
                onChange={e => change({ parent_group: e.target.value, selected:false })} />
                {plan.stock_groups && <small className="block">{item.parent_group.trim().toLowerCase()==="primary"?"Top level":
                  plan.stock_groups.some(g=>g.toLowerCase()===item.parent_group.trim().toLowerCase())?"Existing Tally group":"New group requires approval"}</small>}
              </label>
              <label>Unit decimals<input type="number" min={0} max={6} value={item.decimal_places}
                onChange={e => change({ decimal_places: Number(e.target.value) })} /></label>
              <label><input type="checkbox" checked={item.batchwise} onChange={e => change({ batchwise: e.target.checked })} />Track batches</label>
            </div></details>}
          </div>;
        })}</div>
      </fieldset>
      <fieldset disabled={busy}>
        <legend>Accounting ledgers · {ledgers.length} of {plan.ledgers.length} selected</legend>
        <p>Choose applicable starter accounts and confirm VAT registration and rates. Check for equivalent accounts with different names. Existing balances stay unchanged.</p>
        <div className="max-h-96 overflow-auto rounded-lg bg-white"><table>
          <thead className="sticky top-0"><tr><th>Ledger</th><th>Group</th><th>Source</th><th>Action</th></tr></thead>
          <tbody>{plan.ledgers.map((r, index) => {
            const change = (values: Partial<Ledger>) => edit({ ledgers: plan.ledgers.map((v, i) => i === index ? { ...r, ...values } : v) });
            const editable = r.action === "Review" || r.source === "Starter suggestion";
            return <tr key={index}><td className="min-w-60"><label>
              <input type="checkbox" disabled={r.action === "Conflict" || !r.name.trim()} checked={r.selected}
                onChange={e => change({ selected: e.target.checked })} />{r.name || "Bank ledger"}
            </label>
            {editable && <details open={r.action === "Review"}><summary className="cursor-pointer text-xs text-blue-800">Edit ledger name</summary>
              <input aria-label={"Edit " + (r.name || "bank ledger")}
                placeholder={r.group === "Bank Accounts" ? "Bank name and account reference" : "Tally ledger name"} value={r.name}
                onChange={e => change({ name: e.target.value, selected: !!e.target.value.trim() })} /></details>}</td>
              <td>{r.group}</td><td>{r.purpose && <strong className="block">{r.purpose}</strong>}{r.source} · {r.confidence}/100
                <DecisionSummary row={r}/><SourceProof rows={r.evidence}/>
                {(r.prefilled || ["Bank Accounts","Duties & Taxes"].includes(r.group) || (r.group==="Cash-in-Hand" && r.action==="Create")) &&
                  (r.prefilled?<p className="text-emerald-800">Filled in for you. {r.prefilled.reason} Check it before approval.</p>:
                  <p className="text-amber-800">Verify this account and the company settings before approval.</p>)}
              </td><td>{r.action}{r.action === "Conflict" && !r.review_reasons?.includes(r.note) && <p className="text-amber-800">{r.note}</p>}</td></tr>;
          })}</tbody>
        </table></div>
      </fieldset>
      {preview && <section className="my-4 rounded-lg border bg-white p-4">
        <strong>Final review · {preview.masters.company}</strong>
        {preview.impact&&<details className="my-2 rounded-lg bg-blue-50 p-3 text-sm">
          <summary className="cursor-pointer font-medium">{preview.impact.files.length} documents in {preview.impact.scope==="company"?"company-wide":"direct"} review scope</summary>
          <p>After Tally verification, eligible drafts and linked documents will be rechecked. Reviewed and posted work remains protected.</p>
          <ul className="max-h-40 overflow-auto">{preview.impact.files.map((file,i)=><li className="break-all" key={i}>{file}</li>)}</ul>
        </details>}
        <p>New groups · {preview.masters.groups.join(", ") || "None"}<br/>New units · {preview.masters.units.join(", ") || "None"}</p>
        {plan.ledgers.some(l=>!l.selected && l.purpose==="Required by documents" && l.action!=="Verify") &&
          <p role="note" className="my-2 rounded-lg bg-amber-50 p-3 font-medium text-amber-900">This selection leaves required accounts unresolved. Affected vouchers still need review. {plan.ledgers.filter(l=>!l.selected && l.purpose==="Required by documents" && l.action!=="Verify").map(l=>l.name).join(", ")}</p>}
        <ul className="max-h-80 divide-y overflow-auto text-sm">
          {preview.masters.warehouses?.map(w=><li key={"w"+w.source} className="py-2">
            {w.create?"Create warehouse under Primary · "+w.target:"Map warehouse · "+w.source+" → "+w.target}</li>)}
          {preview.masters.rows.map(p => <li key={"p" + p.name} className="py-2">
            <strong>{preview.masters.existing_parties.includes(p.name) ? "Verify" : "Create"} · {p.name}</strong> · {p.kind} · {p.trn || "No TRN"}
            <br/>{[p.address, p.city, p.country, p.phone, p.email].filter(Boolean).join(", ")} · {p.credit_days} days · Bill-wise {p.maintain_billwise ? "on" : "off"}</li>)}
          {preview.masters.items.map(i => <li key={"i" + i.name} className="py-2">
            {preview.masters.existing_items.includes(i.name) ? "Verify" : "Create"} · {i.name} · {i.parent_group} · {i.unit} · {i.decimal_places} decimals · Batches {i.batchwise ? "on" : "off"}</li>)}
          {preview.ledgers?.rows.map(r => <li key={"l" + r.name} className="py-2">{r.action} · {r.name} · {r.group} · {r.note}</li>)}
        </ul>
        <p>Approval creates missing masters and verifies them in Tally. Eligible documents return to voucher preparation. Posting requires separate approval.</p>
      </section>}
      <div className="mt-4 flex flex-wrap gap-2">
        {preview ? <Button type="button" disabled={busy || running || discovering || !count} onClick={submit}>
          Approve and verify selected masters</Button> :
          error ? <Button type="button" disabled={busy || !count} onClick={() => { setError(""); setRetry(v => v + 1); }}>Retry preview</Button> :
          <span role="status">{!count ? "Select masters to preview." : discovering ? "Waiting for discovery…" : "Checking selected masters against Tally…"}</span>}
        <Button type="button" variant="outline" disabled={busy} onClick={() => { setPlan(undefined); setPreview(undefined); setError(""); }}>Discard suggestions</Button>
      </div>
    </>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
