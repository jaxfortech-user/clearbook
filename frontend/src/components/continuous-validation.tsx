"use client"

import {useEffect, useState} from "react"
import {api} from "@/lib/api"

type Source = {id:string; name:string; position:number}
type Finding = {area:string; code:string; severity:string; message:string; fields:string[]; documents:Source[]; voucher?:string}
type Snapshot = {
  state:"checked"; checked_at:string; documents:number; vouchers:number; total:number;
  findings:Finding[]; counts:Record<string,number>; checks:Record<string,number>; catalog_checked?:string
} | {state:"pending"|"retrying"|"offline"}

export function ContinuousValidation({client,openSource}:{client:string;openSource:(doc:Source)=>void}){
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
    <details>
      <summary className="cursor-pointer font-medium text-blue-800">
        {data.total?[String(counts.conflict||0)+" conflicts",String(counts.review||0)+" to review",String(counts.open||0)+" open"].join(" · "):
          data.documents||data.vouchers?"No exceptions detected in available evidence":"No activity to check"}
      </summary>
      <p className="my-2 text-sm">Checks use saved evidence. Open balances can be normal. These results do not grant approval or certify live Tally balances.</p>
      <p className="text-sm text-slate-600">VAT comparisons {checks.vat_comparisons||0} · Company tax IDs matched {checks.company_ids||0} · Confirmed links {checks.confirmed_links||0} · Bank matches {checks.bank_matches||0} · Stock items matched {checks.stock_matches||0}</p>
      {data.catalog_checked&&<small>Inventory catalog refreshed {new Date(data.catalog_checked).toLocaleString()}</small>}
      <ul className="divide-y divide-slate-200">
        {data.findings.map((f,index)=><li key={index} className="break-words py-3 text-sm">
          <strong className={f.severity==="conflict"?"text-red-800":"text-slate-800"}>{f.area} · {f.severity}</strong>
          <p>{f.message}</p>
          {f.fields.length>0&&<small>{f.fields.map(x=>x.replaceAll("_"," ")).join(", ")}</small>}
          <div className="flex flex-wrap gap-3">
            {f.documents.map(d=><button key={d.id} className="break-all py-1 text-blue-800 underline" onClick={()=>openSource(d)}>{d.name}</button>)}
            {!f.documents.length&&f.voucher&&<small>Voucher {f.voucher}</small>}
          </div>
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
