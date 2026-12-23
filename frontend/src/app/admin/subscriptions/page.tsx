"use client";
import { Statements, money, type Bill } from "@/components/usage-statement";
import Link from "next/link";
import {useEffect,useState,type FormEvent} from "react";
import {api} from "@/lib/api";
import type {Plan} from "@/components/trial-meter";

type Firm=Plan & {name:string;email:string;country:string};
type Listing={items:Firm[];metrics:Record<string,number>};
type History={bills:Bill[];tokens:number;estimated_usd:number|null;connectors:number;usage:{state:string;files:number;attempts:number}[];events:{action:string;when:string;actor:string;reason?:string}[]};
const url="/api/v1/admin/subscriptions";
const field="block mt-1 rounded-lg border border-slate-300 text-base px-3 py-2 w-full";

function Editor({firm,done}:{firm:Firm;done:()=>void}){
  const [tier,setTier]=useState("starter");
  const [action,setAction]=useState("limits");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [history,setHistory]=useState<History>();
  useEffect(()=>{
    api.get<History>(url+"/"+firm.tenant_id).then(setHistory).catch(e=>setError(e.message));
  },[firm.tenant_id]);
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    const payload=Object.fromEntries(new FormData(e.currentTarget));
    setBusy(true);
    try{
      await api.post(url+"/"+firm.tenant_id,payload);
      done();
    }catch(e){setError((e as Error).message)}
    finally{setBusy(false)}
  }
  return <div className="mt-5 grid lg:grid-cols-2 gap-7">
    <form onSubmit={submit} className="space-y-4">
      <label className="block">Change<select className={field} name="action" value={action} onChange={e=>setAction(e.target.value)}>
        <option value="limits">Adjust team seats</option>
        {firm.plan==="trial"&&<option value="extend">Extend trial</option>}
        {!firm.suspended&&(firm.plan==="trial"||firm.expired)&&<option value="activate">Start or renew annual plan</option>}
        {firm.suspended?<option value="resume">Resume</option>:<option value="suspend">Suspend</option>}
      </select></label>
      {action==="activate"&&<>
        <p className="text-amber-800">Starts a new 12-month term immediately and resets document usage. Confirm the signed order first. No payment is collected.</p>
        <label className="block">Annual plan<select name="plan" className={field} value={tier} onChange={e=>setTier(e.target.value)}>
          <option value="starter">Starter · $2,000</option><option value="pro">Pro · $4,500</option><option value="enterprise">Enterprise Solution</option>
        </select></label>
        {tier==="enterprise"?<label className="block">Agreed annual USD fee · unlimited clients and documents<input required type="number" name="enterprise_usd" min={1} max={10000000} className={field}/></label>:
          <p>{tier==="starter"?"5 clients · 5,000 documents · $0.15 per extra":"12 clients · 15,000 documents · $0.09 per extra"}</p>}
      </>}
      {action==="extend"&&<label className="block">Days<input className={field} required type="number" min={1} max={366} name="days"/></label>}
      {["activate","limits"].includes(action)&&<label className="block">Active user seats<input className={field} name="seats" type="number" min={1} required defaultValue={firm.seats}/></label>}
      <label className="block">Reason for change<input name="reason" required minLength={5} maxLength={400} className={field}/></label>
      {error&&<p role="alert" className="text-red-700">{error}</p>}
      <button disabled={busy} className="rounded-lg px-4 py-2 bg-blue-700 text-white">Apply to {firm.name}</button>
    </form>
    {history&&<section className="space-y-2 min-w-0">
      <Statements bills={history.bills} tenant={firm.tenant_id}/>
      <h3 className="font-semibold">Lifetime processing · {history.connectors} connected PCs</h3>
      <p>{history.tokens} extraction tokens · {history.estimated_usd===null?"Cost rates unconfigured":"Estimated USD "+history.estimated_usd}</p>
      {history.usage.map(u=><p key={u.state}>{u.state} · {u.files} files · {u.attempts} attempts</p>)}
      <h3 className="font-semibold mt-4">Recent activity (UTC)</h3>
      <div className="max-h-64 overflow-auto">{history.events.map((ev,i)=><p className="py-2 border-b border-slate-200 break-words" key={i}>{ev.when.slice(0,16).replace("T"," ")} · {ev.action} · {ev.actor} {ev.reason}</p>)}</div>
    </section>}
  </div>;
}

export default function Subscriptions(){
  const [result,setResult]=useState<Listing>();
  const [open,setOpen]=useState("");
  const [offset,setOffset]=useState(0);
  const [error,setError]=useState("");
  const [revision,refresh]=useState(0);
  useEffect(()=>{
    let active=true;
    api.get<Listing>(url+"?offset="+offset).then(data=>{if(active){setResult(data);setError("")}}).catch(e=>{if(active)setError(e.message)});
    return ()=>{active=false};
  },[offset,revision]);
  const m=result?.metrics;
  return <main className="min-h-screen bg-slate-100 text-blue-950 py-10 px-5">
    <div className="max-w-6xl mx-auto space-y-5">
      <Link href="/admin/tenants" className="underline">All CA firms</Link>
      <h1 className="font-bold text-3xl">Trials and subscriptions</h1>
      <p>Self-service firms only. Upgrade requests appear first.</p>
      {result && <Link className="underline" href="/admin/turnstile">Test signup security</Link>}
      {error&&<p role="alert" className="text-red-700">{error}</p>}
      {m&&<div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {Object.entries({"Firms":m.total,"Active trials":m.active,"Expired periods":m.expired,"Suspended":m.suspended,"Active paid":m.paid,"Converted":m.total?(100*m.converted/m.total).toFixed(1)+"%":"—","Annual fees (USD)":money(m.annual_cents??0)}).map(([key,value])=><div key={key} className="p-4 rounded-xl bg-white text-sm">{key}<strong className="block text-2xl">{value}</strong></div>)}
      </div>}
      {result?.items.map(f=><section key={f.tenant_id} className="bg-white rounded-2xl p-5 text-sm">
        <button className="grid gap-3 w-full sm:grid-cols-[2fr_1fr_1fr_auto] text-left items-center" onClick={()=>setOpen(open===f.tenant_id?"":f.tenant_id)}>
          <span className="break-all"><strong className="block text-base">{f.name}</strong>{f.email} · {f.country}</span>
          <span>{f.plan} · {f.suspended?"Suspended":f.expired?"Expired":f.end.slice(0,10)}{f.requested&&<strong className="block text-amber-700">Upgrade requested</strong>}</span>
          <span>{f.used} used · {f.pending} pending / {f.documents||"Unlimited"} files<br/>{f.active_clients} / {f.clients||"Unlimited"} clients</span>
          <span className="text-blue-700 font-bold">{open===f.tenant_id?"Close":"Manage"}</span>
        </button>
        {open===f.tenant_id&&<Editor firm={f} done={()=>{setOpen("");refresh(n=>n+1)}}/>}
      </section>)}
      {m&&m.total===0&&<p>No self-service registrations yet.</p>}
      <div className="flex gap-4"><button disabled={!offset} onClick={()=>setOffset(offset-25)}>Previous</button><button disabled={!m||offset+25>=m.total} onClick={()=>setOffset(offset+25)}>Next</button></div>
    </div>
  </main>;
}
