"use client";
import { Button } from "@/components/ui/button";
import { useEffect, useState } from "react";
import { api, uploadDocument } from "@/lib/api";
import { parseInventoryImport } from "@/lib/inventory-import";
import styles from "./setup-form.module.css";

const templates = {
  lines: "ledger,group,type,amount\n",
  bills: "ledger,reference,date,type,amount\n",
  inventory: "name,unit,godown,batch,quantity,value\n",
};

const money = (value: unknown) => new Intl.NumberFormat("en-AE", {style:"currency",currency:"AED"}).format(Number(value || 0));
const displayDate = (value: string) => value ? new Intl.DateTimeFormat("en-GB",{day:"2-digit",month:"short",year:"numeric",timeZone:"UTC"}).format(new Date(value)) : "Not specified";

function SavedOpeningPlan({job, busy, approve}: {job:any; busy:boolean; approve:()=>void}) {
  const plan=job.payload || {};
  const lines=plan.lines || [], bills=plan.bills || [], inventory=plan.inventory || [];
  const debit=lines.filter((r:any)=>r.type==="debit").reduce((n:number,r:any)=>n+Number(r.amount),0);
  const credit=lines.filter((r:any)=>r.type==="credit").reduce((n:number,r:any)=>n+Number(r.amount),0);
  const stock=inventory.reduce((n:number,r:any)=>n+Number(r.value),0);
  const verified=job.state==="verified";
  const approved=Boolean(plan.approved_by);
  const tables=[
    {title:"Opening trial balance",rows:lines,columns:[["ledger","Ledger"],["group","Group"],["type","Debit / credit"],["amount","Amount"]]},
    {title:"Outstanding customer and supplier bills",rows:bills,columns:[["ledger","Party"],["reference","Bill reference"],["date","Bill date"],["type","Debit / credit"],["amount","Amount"]]},
    {title:"Opening stock allocations",rows:inventory,columns:[["name","Item"],["unit","Unit"],["godown","Warehouse"],["batch","Batch"],["quantity","Quantity"],["value","Value"]]},
  ];
  return <article className={styles.savedPlan} aria-label="Saved opening plan">
    <h3>Saved opening plan — {verified?"Verified in Tally":job.state==="needs_attention"?"Needs attention":approved?"Approved; verification pending":"Ready for CA review"}</h3>
    <dl className={styles.facts}>
      <div><dt>Financial year starts</dt><dd>{displayDate(plan.financial_year_start)}</dd></div>
      <div><dt>Cutover date</dt><dd>{displayDate(plan.cutover_date)}</dd></div>
      <div><dt>Setup type</dt><dd>{plan.mode==="migration"?"Balances brought forward":"New books"}</dd></div>
      <div><dt>Supporting documents</dt><dd>{plan.source_document_ids?.length || 0}</dd></div>
    </dl>
    <dl className={styles.facts + " " + styles.totals}>
      <div><dt>Debits</dt><dd>{money(debit)}</dd></div>
      <div><dt>Credits</dt><dd>{money(credit)}</dd></div>
      <div><dt>Difference</dt><dd>{money(debit-credit)}</dd></div>
      <div><dt>Stock value</dt><dd>{money(stock)}</dd></div>
    </dl>
    {tables.map(({title,rows,columns})=><details key={title} className={styles.reviewDetails}>
      <summary>{title} ({rows.length})</summary>
      {rows.length ? <div className={styles.reviewTable} role="region" aria-label={title} tabIndex={0}><table>
        <thead><tr>{columns.map(([key,label])=><th key={key} scope="col" className={["amount", "value", "quantity"].includes(key) ? styles.number : undefined}>{label}</th>)}</tr></thead>
        <tbody>{rows.map((row:any,index:number)=><tr key={index}>{columns.map(([key])=><td key={key} className={["amount", "value", "quantity"].includes(key) ? styles.number : undefined}>{key==="amount"||key==="value"?money(row[key]):key==="date"?displayDate(row[key]):key==="type"?(row[key]==="debit"?"Debit":"Credit"):String(row[key] === "" ? "—" : row[key] ?? "—")}</td>)}</tr>)}</tbody>
      </table></div>:<p>None included.</p>}
    </details>)}
    <details className={styles.reviewDetails}>
      <summary>Review note and approval details</summary>
      <p className={styles.hint}>Plan reference: {job.id}</p>
      <p><strong>Date alignment:</strong> {plan.align_empty_company_books_begin?"Approved for the empty company if required":"Company dates must already match this plan"}</p>
      <p><strong>VAT control ledgers:</strong> {plan.vat_control_ledgers?.length?plan.vat_control_ledgers.join(" / "):"No net VAT presentation selected"}</p>
      <h3>Review note</h3><p className={styles.reviewNote}>{plan.review_note || "No review note recorded."}</p>
      <p><strong>Prepared by:</strong> {plan.prepared_by}</p>
      {approved && <p><strong>Approved by:</strong> {plan.approved_by}{plan.prepared_by===plan.approved_by?" (same CA as preparer)":""}</p>}
    </details>
    {verified && <p role="status">Opening balances, bills and stock were verified in Tally.</p>}
    {job.progress?.error && <div role="alert"><strong>Verification needs attention</strong><p>{job.progress.error}</p><p>Some opening balances may already be applied. Keep this saved plan and resume it after resolving the issue.</p></div>}
    {!verified && <>
      <p>{approved?"Approval is recorded. Resume this plan to check existing balances and continue verification.":"Review the saved balances, bills, stock and evidence before approving. Approval applies this plan in Tally."}</p>
      <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={approve}>{busy?"Checking Tally…":approved?"Resume approved plan and verify in Tally":"Approve reviewed plan and verify in Tally"}</Button>
    </>}
  </article>;
}

export function OpeningCutoverSetup({ clientId }: { clientId: string }) {
  const [data, setData] = useState<any>(null);
  const [financialYear,setFinancialYear]=useState("");
  const [date, setDate] = useState("");
  const [mode, setMode] = useState("migration");
  const [inputVat,setInputVat]=useState(""),[outputVat,setOutputVat]=useState("");
  const [align, setAlign] = useState(false);
  const [sources, setSources] = useState<string[]>([]);
  const [tables, setTables] = useState<Record<string, any[]>>({ lines: [], bills: [], inventory: [] });
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const root = `/api/v1/clients/${clientId}`;
  async function load() { setData(await api.get<any>(root + "/tally-setup")); }
  useEffect(() => { setData(null); setSources([]); setTables({lines:[],bills:[],inventory:[]}); void load().catch(e => setError(e.message)); }, [clientId]); // eslint-disable-line react-hooks/exhaustive-deps
  async function act(work: () => Promise<void>) {
    setBusy(true); setError("");
    try { await work(); await load(); } catch (e) { setError(e instanceof Error ? e.message : "Opening setup failed"); }
    finally { setBusy(false); }
  }
  const jobs = (data?.jobs || []).filter((j: any) => j.kind === "company_opening" || j.payload?.kind === "company_opening");
  const dr = tables.lines.filter(r => r.type === "debit").reduce((n,r) => n + Number(r.amount),0);
  const cr = tables.lines.filter(r => r.type === "credit").reduce((n,r) => n + Number(r.amount),0);
  return <section className={styles.panel} aria-label="Opening balances and migration">
    <h2>Opening balances and migration</h2>
    {error && <p role="alert">{error}</p>}
    {jobs.map((job:any)=><SavedOpeningPlan key={job.id} job={job} busy={busy} approve={()=>void act(async()=>{await api.post(root+`/opening-plan/${job.id}/approve`,{});})}/>)}
    <details open={!jobs.length} className={styles.reviewDetails + " " + (jobs.length ? "mt-4" : "")}>
      <summary>{jobs.length?"Prepare a new opening plan":"Prepare opening balances"}</summary>
      <p className={styles.hint}>Prepare one plan for opening balances, outstanding bills and stock. A CA administrator reviews it. Approval applies the balances in Tally and records the preparer and approver without overwriting historical transactions.</p>
    <div className={styles.grid}>
    <label>Financial year starts <input type="date" value={financialYear} onChange={e=>setFinancialYear(e.target.value)}/></label>
    <label>Cutover date <input type="date" value={date} onChange={e => setDate(e.target.value)} /></label>
    <label>Setup type <select value={mode} onChange={e => setMode(e.target.value)}><option value="migration">Balances brought forward</option><option value="books_inception">New books</option></select></label>
    </div>
    <p><label><input type="checkbox" checked={align} onChange={e => setAlign(e.target.checked)} /> Approve the reviewed financial-year and books-beginning dates for the empty target company if they differ.</label></p>
    <div className={styles.upload}>
    <label>Attach original opening statements <input type="file" multiple disabled={busy} onChange={e => {
      const files = Array.from(e.target.files || []);
      void act(async () => { const ids: string[]=[]; for (const file of files) ids.push((await uploadDocument(file,clientId)).id); setSources(old => [...old,...ids]); });
    }} /></label>
    <p>{sources.length} supporting documents attached.</p>
    </div>
    {Object.entries(templates).map(([kind,header]) => <div key={kind} className={styles.upload}>
      <label htmlFor={`${clientId}-opening-${kind}`}><strong>{kind === "lines" ? "Opening trial balance" : kind === "bills" ? "Outstanding customer and supplier bills" : "Opening stock allocations"}</strong></label>
      <p className={styles.hint}>CSV columns: {header.trim()}</p>
      <input id={`${clientId}-opening-${kind}`} type="file" accept=".csv" disabled={busy} onChange={e => { const file=e.target.files?.[0]; if(file) void act(async()=>{const rows=parseInventoryImport(await file.text());setTables(old=>({...old,[kind]:rows}));}); }} />
      <p>{tables[kind].length} rows loaded</p>
      {tables[kind].length > 0 && <div style={{overflowX:"auto",maxHeight:180}}><table><thead><tr>{Object.keys(tables[kind][0]).filter(key=>!key.startsWith("source_")).map(k=><th key={k}>{k}</th>)}</tr></thead><tbody>{tables[kind].map((row,i)=><tr key={i}>{Object.entries(row).filter(([key])=>!key.startsWith("source_")).map(([key,value])=>{
        const choices: string[] = kind === "inventory" && key === "godown" ? data?.setup?.catalog?.godowns || []
          : kind === "inventory" && key === "name" ? (data?.setup?.catalog?.stock_items || []).map((item:any)=>item.name) : [];
        return <td key={key} style={{padding:5}}>{choices.length ? <select value={String(value)} onChange={e=>setTables(old=>({...old,[kind]:old[kind].map((item,j)=>j===i?{...item,[key]:e.target.value,[key==="godown"?"source_godown":"source_name"]:item[key==="godown"?"source_godown":"source_name"]||item[key]}:item)}))}>
          {!choices.includes(String(value))&&<option value={String(value)}>Match: {String(value)}</option>}{choices.map(name=><option key={name} value={name}>{name}</option>)}
        </select>:String(value)}</td>;
      })}</tr>)}</tbody></table></div>}
    </div>)}
    <div className={styles.summary}>
    <p>Debits AED {dr.toFixed(2)} · Credits AED {cr.toFixed(2)} · Difference AED {(dr-cr).toFixed(2)}</p>
    {!tables.lines.length && <p className={styles.hint}>Upload the opening trial balance to calculate reconciliation totals.</p>}
    </div>
    <div className={styles.grid}>
    <label>Opening input VAT control ledger (optional) <input value={inputVat} onChange={e=>setInputVat(e.target.value)}/></label>
    <label>Opening output VAT control ledger (optional) <input value={outputVat} onChange={e=>setOutputVat(e.target.value)}/></label>
    </div>
    <p>Select both control ledgers to present a single net VAT balance.</p>
    <label>Review note <textarea rows={4} value={note} onChange={e=>setNote(e.target.value)} placeholder="Explain the cutover source and completed reconciliations" /></label>
    <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy || !data?.setup?.company_guid || !date || !sources.length || !tables.lines.length || note.trim().length<10} onClick={()=>void act(async()=>{
      await api.post(root+"/opening-plan",{company_guid:data.setup.company_guid,cutover_date:date,financial_year_start:financialYear||null,mode,align_empty_company_books_begin:align,source_document_ids:sources,vat_control_ledgers:[inputVat,outputVat].filter(Boolean),...tables,review_note:note});
    })}>Prepare for CA review</Button>
    </details>
  </section>;
}
