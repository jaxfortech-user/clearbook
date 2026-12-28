"use client"

import {useEffect, useState} from "react"
import {api} from "@/lib/api"

type Source = {id:string; name:string; position:number}
type Finding = {missing_drafts?:string[];area:string; code:string; severity:string; message:string; fields:string[]; documents:Source[]; voucher?:string; vouchers?:string[]; occurrences?:number; related_reasons?:string[]}
type Coverage = {complete:boolean; bound:boolean; fresh:string[]; stale:string[]; missing:string[];
  counts:Record<string,number>; times:Record<string,string|null>}
type Connection = {assigned:boolean; pc:boolean; tally:boolean; company:boolean|null; preparing:number;
  discovery?:{state:string;at:string}; execution?:{state:string;at:string};
  batch?:{state:string;steps:number;verified:number;at:string};
  refresh?:{state:string; wait?:string; at:string; attempts:number}|null}
const sections = {ledger_names:"Ledgers",stock_items:"Stock items",units:"Units",godowns:"Warehouses",stock_groups:"Stock groups"}
function localTime(value:string){
  const date=new Date(/(Z|[+-]\d\d:\d\d)$/.test(value)?value:value+"Z")
  return Number.isFinite(date.getTime())?date.toLocaleString():"Unknown"
}
function MasterHealth({health,link}:{health:Coverage;link:Connection}){
  const job=link.refresh
  const busy=job && ["running","retry","queued"].includes(job.state)
  const help=!link.assigned?"Select a Tally PC in Settings.":!link.pc?"Start the connector on the assigned PC.":
    !link.tally?"Open Tally and check that it responds.":link.company===false?"Open this company in Tally.":
    link.company===null?"Waiting for the connector to confirm the open company.":
    busy?"Checking company masters. Saved results remain visible.":
    !health.bound?"Verify the linked company in Tally setup.":
    !health.complete?"Check master setup before creating missing accounts. An unavailable list cannot prove an account is missing.":
    job?.state==="needs_attention"?"The last automatic refresh needs review. Check the saved verification times below.":""
  return <div className="my-3 rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h4 className="font-semibold">Tally and company masters</h4>
      <span className={health.complete?"text-emerald-800":"font-medium text-amber-900"}>{health.complete?"Catalog checked":"Catalog incomplete"}</span>
    </div>
    <p className="my-1">PC {link.pc?"online":link.assigned?"offline":"unassigned"} · Tally {link.tally?"responding":"unconfirmed"} · Company {link.company===true?"open":link.company===false?"closed":"unconfirmed"}</p>
    {help&&<p className="my-2 text-amber-950">{help}</p>}
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
      {Object.entries(sections).map(([key,label])=><div key={key} className="rounded-lg bg-white p-2">
        <dt className="text-slate-600">{label}</dt>
        <dd className="font-semibold">{health.fresh.includes(key)?health.counts[key]:health.stale.includes(key)?"Outdated":"Unavailable"}</dd>
        {health.times[key]&&<dd className="text-xs text-slate-600">{localTime(health.times[key]!)}</dd>}
      </div>)}
    </dl>
    <p className="mt-2">{link.preparing} preparation jobs pending{job?" · Last automatic refresh "+job.state.replaceAll("_"," ")+" · "+localTime(job.at):""}</p>
  </div>
}
function SetupExecution({link,masters}:{link:Connection;masters?:()=>void}){
  const batch=link.batch
  const progress=(state?:string)=>({
    queued:"Queued",running:"In progress",retry:"Waiting to retry",needs_attention:"Needs review",
    done:"Completed",failed:"Failed",cancelled:"Cancelled"
  } as Record<string,string>)[state||""]||state?.replaceAll("_"," ")||"No recorded job"
  return <div className="my-3 rounded-lg border p-3 text-sm">
    <h4 className="font-semibold">Tally master setup</h4>
    <p>Discovery · {progress(link.discovery?.state)} {link.discovery&&localTime(link.discovery.at)}</p>
    <p>Latest setup job · {progress(link.execution?.state)} {link.execution&&localTime(link.execution.at)}</p>
    {batch?<p>Latest approved batch for this company · {batch.verified} of {batch.steps} steps verified · {localTime(batch.at)}.
      {batch.state==="verified"&&batch.verified===batch.steps?" Check remaining requirements against the refreshed catalog.":" Check progress before retrying any write."}</p>:
      <p>No approved batch recorded for this Tally company. Discovery alone does not create masters.</p>}
    {masters?<button type="button" className="mt-2 font-medium text-blue-800 underline" onClick={masters}>Review requirements and approvals</button>:
      <p>Ask a senior accountant to review any outstanding setup requests.</p>}
  </div>
}
type Statement = {file:string;blocker?:string;queued?:boolean;attention?:boolean;token?:string;account?:string;count?:number;start?:string;end?:string;opening?:string;closing?:string}
type SetupPlan = {
  missing_drafts?:(Source & {reasons:string[]})[];
  mode?:"refresh"|"empty_inventory"|"existing"; blocked:number; priorities:{message:string;documents:number}[];
  returns:{physical:string;financial:string;movement:string;adjustment:string;direction:string;check_order:boolean}[];
  statements:Record<string,Statement>
}

function BankDraft({client,id,row,ready}:{client:string;id:string;row:Statement;ready:boolean}){
  const [busy,setBusy]=useState(false)
  const [saved,setSaved]=useState(false)
  const [message,report]=useState("")
  async function save(){
    if(!row.token||busy||saved)return
    setBusy(true)
    try{
      await api.post("/api/v1/accounting-review/"+encodeURIComponent(client)+"/continuous-validation/statements/"+encodeURIComponent(id)+"/"+row.token,{})
      setSaved(true)
      report("Draft saved. Review the rows in Bank Reconciliation.")
    }catch(error){report(error instanceof Error?error.message:"Could not save. Check Bank Reconciliation before retrying.")}
    finally{setBusy(false)}
  }
  return <details className="my-2 rounded-lg border bg-white p-3">
    <summary className="cursor-pointer font-medium">Bank statement · {row.file} · {saved?"Draft saved":row.token?row.count+" rows prepared"+(row.blocker?" · Blocked":row.queued?" · Automatic check queued":""):"Check source"}</summary>
    {row.token?<><p className="mt-2">{row.account} · {row.start} to {row.end}</p>
      <p>Opening {row.opening} · Closing {row.closing}</p>
      <p>Saving creates unmatched rows for review. No Tally entries are posted.</p>
      {row.attention&&<p>Automatic saving needs review. Check the bank ledger and existing periods before retrying.</p>}
      {row.blocker?<p className="font-medium text-amber-900">{row.blocker}</p>:ready?<button type="button" className="mt-2 rounded-lg bg-blue-800 px-3 py-2 text-white disabled:opacity-60" disabled={busy||saved||row.queued} onClick={save}>
        {saved?"Saved":row.queued?"Waiting for automatic checks":busy?"Checking bank ledger…":"Save reconciliation draft"}</button>:<p>Verify company masters first.</p>}</>:
      <p>Check the bank account, dates, duplicate movements and balances against the original.</p>}
    {message&&<p role="status">{message}</p>}
  </details>
}

function SetupPriorities({plan,client,ready,masters}:{plan:SetupPlan;client:string;ready:boolean;masters?:()=>void}){
  if(!plan.priorities.length&&!plan.returns.length&&!Object.keys(plan.statements).length)return null
  return <div className="my-3 rounded-xl bg-slate-50 p-4 text-sm [overflow-wrap:anywhere]">
    <h4 className="font-semibold">Company setup and follow-up</h4>
    {!!plan.priorities.length&&<>
      {plan.mode==="empty_inventory"&&<p className="my-1">Tally returned no stock items. Set up inventory only for goods this company tracks.</p>}
      {plan.mode==="refresh"&&<p className="my-1">Refresh the incomplete catalog before creating accounts.</p>}
      <p className="mb-2">{plan.blocked} documents awaiting masters. Start with shared requirements. A document can appear more than once.</p>
      <ol className="divide-y divide-slate-200">{plan.priorities.map((r,i)=><li key={i} className="py-2">
        <strong>{r.documents} {r.documents===1?"document":"documents"}</strong> · {r.message}
      </li>)}</ol>
      {masters&&<button type="button" className="rounded-lg border bg-white px-3 py-2 font-medium text-blue-800" onClick={masters}>Review company setup plan</button>}
    </>}
    {plan.returns.map((r,i)=><div className="my-2 rounded-lg border bg-white p-3" key={i}>
      <strong>Separate stock and credit dates</strong>
      <p>{r.movement} · Check stock {r.direction} against {r.physical}.</p>
      <p>{r.adjustment} · Review {r.financial} as a financial adjustment. Avoid counting stock twice.</p>
      {r.check_order&&<p>Credit precedes the return. Verify the sequence.</p>}
    </div>)}
    {Object.entries(plan.statements).map(([id,row])=><BankDraft key={client+id+row.token} client={client} id={id} row={row} ready={ready}/>)}
  </div>
}

type Snapshot = {
  setup_plan?:SetupPlan;
  master_health?:Coverage;connection?:Connection;
  state:"checked"; checked_at:string; documents:number; vouchers:number; total:number;
  findings:Finding[]; counts:Record<string,number>; checks:Record<string,number>; catalog_checked?:string
} | {state:"pending"|"retrying"|"offline"}

export function ContinuousValidation({client,openSource,masters,evidence}:{
  client:string;openSource:(doc:Source)=>void;masters?:()=>void;evidence:()=>void
}){
  return <CompanyValidation key={client} client={client} openSource={openSource} masters={masters} evidence={evidence}/>
}

function CompanyValidation({client,openSource,masters,evidence}:{
  client:string;openSource:(doc:Source)=>void;masters?:()=>void;evidence:()=>void
}){
  const [offset,page]=useState(0)
  const [data,set]=useState<Snapshot>({state:"pending"})
  useEffect(()=>{
    const ctrl=new AbortController()
    let timer:ReturnType<typeof setTimeout>
    async function load(){
      let wait=15000
      try{
        const url="/api/v1/accounting-review/"+encodeURIComponent(client)+"/continuous-validation?offset="+offset
        const snapshot=await api.get<Snapshot>(url,ctrl.signal)
        if(ctrl.signal.aborted)return
        if(snapshot.state==="checked"&&offset&&offset>=snapshot.total)page(0)
        if(snapshot.state==="pending")wait=4000
        set(snapshot)
      }catch{
        if(!ctrl.signal.aborted)set({state:"offline"})
      }finally{
        if(!ctrl.signal.aborted)timer=setTimeout(load,wait)
      }
    }
    void load()
    return ()=>{ctrl.abort();clearTimeout(timer)}
  },[client,offset])
  const heading="Continuous checks"
  if(data.state!=="checked")return <p className="rounded-xl border border-slate-200 bg-white p-4 text-sm">
    <strong>{heading}</strong> · {data.state==="pending"?"Updating results…":data.state==="retrying"?
      "Checks are incomplete. The server will retry automatically.":"Results unavailable. Reconnecting…"}
  </p>
  const {checks,counts}=data
  function move(n:number){set({state:"pending"});page(n)}
  return <section aria-label={heading} className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 text-slate-800">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold">{heading}</h3>
      <small>Checked {new Date(data.checked_at).toLocaleString()}</small>
    </div>
    <p className="my-2 text-sm">{checks.extracted||0} of {data.documents} originals extracted · {checks.balanced||0} of {data.vouchers} journals balanced · {checks.readbacks||0} of {checks.posted||0} postings with saved verification</p>
    {data.master_health&&data.connection&&<MasterHealth health={data.master_health} link={data.connection}/>}
    {data.master_health&&<p className="mb-2 text-sm">{checks.stage_master_review||0} documents need master review · {checks.stage_accounting_review||0} need accounting review · {checks.stage_ready_for_review||0} ready for review</p>}
    {data.connection&&<SetupExecution link={data.connection} masters={masters}/>}
    {!!data.setup_plan?.missing_drafts?.length&&<details className="mb-3 rounded-lg border border-amber-300 p-3 text-sm">
      <summary className="cursor-pointer font-semibold">{data.setup_plan.missing_drafts.length} originals without an active voucher</summary>
      <p>These documents are already included in the findings below.</p>
      {data.setup_plan.missing_drafts.map(doc=><div key={doc.id} className="my-2 break-words">
        <button type="button" onClick={()=>openSource(doc)} className="break-all font-medium text-blue-800 underline">{doc.name}</button>
        <ul className="list-disc pl-5">{doc.reasons.map(reason=><li key={reason}>{reason}</li>)}</ul>
      </div>)}
    </details>}
    {!!(checks.statement_rows_prepared||checks.bank_transactions)&&<p className="text-sm">
      Bank reconciliation · {checks.statement_rows_prepared||0} rows awaiting save · {checks.bank_transactions||0} saved · {checks.bank_matches||0} matched to verified postings
    </p>}
    {!!checks.asset_decisions_verified&&<p className="text-sm">{checks.asset_decisions_verified} asset decisions verified against company accounts</p>}
    {data.setup_plan&&<SetupPriorities plan={data.setup_plan} client={client} masters={masters} ready={!!data.master_health?.complete}/>}
    <details>
      <summary className="cursor-pointer font-medium text-blue-800">
        {data.total?[String(counts.conflict||0)+" conflicts",String(counts.review||0)+" to review",String(counts.open||0)+" open",String(counts.info||0)+" informational"].join(" · "):
          data.documents||data.vouchers?"No exceptions detected in available evidence":"No activity to check"}
      </summary>
      <p className="my-2 text-sm">Checks use saved evidence. Open balances can be normal. These results do not grant approval or certify live Tally balances.</p>
      {checks.verified_dependencies!==undefined&&<div className="my-3 grid gap-3 text-sm md:grid-cols-2">
        <div className="rounded-lg border border-slate-200 p-3">
          <h4 className="font-semibold">Invoice follow-up</h4>
          <p>{checks.invoices_outstanding||0} outstanding · {checks.invoices_partially_settled||0} partly paid · {checks.invoices_past_due||0} past due · {checks.invoices_credit_outstanding||0} credit balances</p>
          <p className="mt-1 text-slate-600">{checks.verified_dependencies} links supported by source documents. Posting still requires approval.</p>
        </div>
        <div className="rounded-lg border border-slate-200 p-3">
          <h4 className="font-semibold">Bank reconciliation</h4>
          <p>{checks.bank_transactions? (checks.bank_matches||0)+" of "+checks.bank_transactions+" statement entries matched to verified postings":"No reconciliation entries available"}</p>
          {!!checks.bank_transactions&&<p className="mt-1 text-slate-600">{checks.bank_unmatched||0} unverified · {checks.bank_held||0} held for statement checks</p>}
        </div>
      </div>}
      <p className="text-sm text-slate-600">VAT comparisons {checks.vat_comparisons||0} · Company tax IDs matched {checks.company_ids||0} · Confirmed links {checks.confirmed_links||0} · Bank matches {checks.bank_matches||0} · Stock items matched {checks.stock_matches||0}</p>
      {!data.master_health&&data.catalog_checked&&<small>Inventory catalog refreshed {new Date(data.catalog_checked).toLocaleString()}</small>}
      <div className="my-3 grid gap-2 text-sm sm:grid-cols-2">
        <p className="rounded-lg bg-emerald-50 p-3 text-emerald-950">Source evidence supports {checks.supported_chains||0} settlement chains and {checks.bank_corroborated||0} bank movements. Confirmation is separate.</p>
        <p className="rounded-lg bg-slate-50 p-3">{checks.supporting||0} supporting records · {checks.without_voucher||0} other files without vouchers · {checks.ledger_rechecked||0} ledger warnings cleared by a newer catalog</p>
      </div>
      <ul className="divide-y divide-slate-200">
        {data.findings.map((f,index)=><li key={index} className="break-words py-3 text-sm">
          <strong className={f.severity==="conflict"?"text-red-800":"text-slate-800"}>{f.area} · {f.severity==="info"?"For information":f.severity}</strong>
          {(f.occurrences||0)>1&&<span className="ml-2 inline-block rounded bg-blue-50 px-2 text-blue-900">{f.documents.length?f.documents.length+" affected documents":f.occurrences+" related findings"}</span>}
          <p>{f.message}</p>
          {f.missing_drafts?.length&&<p>Draft waiting on review · {f.missing_drafts.join(", ")}</p>}
          {f.related_reasons?.map(reason=><p key={reason} className="text-slate-600">{reason}</p>)}
          {f.area==="Masters"&&(masters?<button className="py-1 font-semibold text-blue-800 underline" onClick={masters}>Review company masters</button>:<small>Ask a senior accountant to review company masters.</small>)}
          {["Bank","Settlement","Evidence"].includes(f.area)&&<button className="py-1 font-semibold text-blue-800 underline" onClick={evidence}>Compare document links</button>}
          {f.fields.length>0&&<small>{f.fields.map(x=>x.replaceAll("_"," ")).join(", ")}</small>}
          {(f.documents.length>0||f.voucher)&&<details open={f.documents.length===1}>
          <summary className="cursor-pointer text-blue-800">Evidence · {f.documents.length} originals</summary>
          <div className="flex flex-wrap gap-3">
            {f.documents.map(d=><button key={d.id} className="break-all py-1 text-blue-800 underline" onClick={()=>openSource(d)}>{d.name}</button>)}
            {(f.vouchers||[f.voucher]).map(id=>id&&<small key={id}>Voucher {id}</small>)}
          </div>
          </details>}
        </li>)}
      </ul>
      {data.total>20&&<div className="flex flex-wrap gap-4">
        <button disabled={!offset} onClick={()=>move(offset-20)}>Earlier findings</button>
        <span>{offset+1}–{Math.min(offset+20,data.total)} of {data.total}</span>
        <button disabled={offset+20>=data.total} onClick={()=>move(offset+20)}>More findings</button>
      </div>}
    </details>
  </section>
}
