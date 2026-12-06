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
    <p>Prepare one plan for the trial balance, outstanding bills and stock. An authorised CA administrator reviews and approves it, including when they prepared the plan. Approval applies the opening balances in Tally and records who prepared and approved them. Existing historical transactions are never overwritten.</p>
    {error && <p role="alert" style={{color:"#b91c1c"}}>{error}</p>}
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
    {jobs.map((job:any)=><div key={job.id} style={{marginTop:16,padding:12,background:"#f8fafc"}}>
      <strong>Opening plan {job.id} · {job.state}</strong>
      <pre style={{whiteSpace:"pre-wrap"}}>{JSON.stringify(job.payload,null,2)}</pre>
      {job.progress?.error && <p role="alert">{job.progress.error}</p>}
      {job.state!=="verified" && <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={()=>void act(async()=>{await api.post(root+`/opening-plan/${job.id}/approve`,{});})}>Approve reviewed plan and verify in Tally</Button>}
    </div>)}
  </section>;
}
