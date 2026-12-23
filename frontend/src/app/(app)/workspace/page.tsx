"use client";
import { Statements, money } from "@/components/usage-statement";
import Link from "next/link";
import {useState,type FormEvent} from "react";
import {usePlan} from "@/components/trial-meter";
import {api} from "@/lib/api";

const steps=[
  ["Add your first client","/clients"],
  ["Connect the client’s Tally PC","/settings/connectors"],
  ["Upload invoices and supporting files","/documents"],
  ["Review your proposals and approve posting","/review"],
  ["Verify posted vouchers","/vouchers"],
  ["Explore financial reports","/reports/trading-dashboard"]
];

export default function Workspace(){
  const {plan,setPlan,error}=usePlan();
  const [message,setMessage]=useState("");
  const [busy,setBusy]=useState(false);
  async function requestUpgrade(){
    if(!plan)return;
    setBusy(true);setMessage("");
    try{await api.post("/api/v1/subscription/upgrade",{});setPlan({...plan,requested:true})}
    catch(e){setMessage((e as Error).message)}
    finally{setBusy(false)}
  }
  async function staff(event:FormEvent<HTMLFormElement>){
    event.preventDefault();
    const form=event.currentTarget;
    setBusy(true);setMessage("");
    try{
      await api.post("/api/v1/auth/register",{...Object.fromEntries(new FormData(form)),role:"ca_staff"});
      setMessage("Staff access created. Share credentials through a secure channel.");form.reset();
    }catch(e){setMessage((e as Error).message)}
    finally{setBusy(false)}
  }
  if(!plan)return <p className="p-8">{error || (plan===null?"Your firm has an existing access agreement.":"Loading workspace...")}</p>;
  const remaining=Math.max(0,plan.documents-plan.used-plan.pending);
  const threshold=[100,90,80].find(n=>plan.documents && plan.used*100>=plan.documents*n);
  const full=plan.plan==="trial" && !remaining;
  const active=plan.active_clients??0;
  return <main className="p-6 lg:p-10 text-[#18284c] max-w-6xl mx-auto space-y-6">
    <section className="bg-[#18284c] text-white p-7 rounded-2xl">
      <p className="text-amber-300 font-bold uppercase tracking-widest text-xs">{plan.plan} · {plan.seats} team members · {plan.clients?plan.clients+" client limit":"Unlimited clients"}</p>
      <h1 className="text-3xl font-semibold my-4">{plan.expired?"Your workspace is read-only":full?"Processing allowance reached":"Your firm workspace"}</h1>
      <p>{plan.expired?"Ended":"Ends"} {new Date(plan.end).toLocaleString()}. {plan.expired?"You can still view and download existing records.":"Only approved entries are posted."}</p>
      <div className="mt-6 grid sm:grid-cols-2 gap-6">
        <div><strong>{plan.documents?remaining.toLocaleString()+" included documents left":"Unlimited documents"}</strong>
          <p>{plan.used} processed · {plan.pending} pending {plan.documents>0 && "of "+plan.documents.toLocaleString()+" documents"}</p>
          {plan.documents>0&&<progress className="block w-full accent-amber-400 mt-2" value={plan.used+plan.pending} max={plan.documents}/>}</div>
        <div><strong>{plan.clients?Math.max(0,plan.clients-active)+" client slots left":"Unlimited client slots"}</strong>
          <p>{active} active {plan.clients>0&&"of "+plan.clients+" clients"}</p>
          {plan.clients>0&&<progress className="block w-full accent-amber-400 mt-2" value={active} max={plan.clients}/>}</div>
      </div>
      <p className="mt-4 text-sm">One multipage invoice in a single file counts once. Pending files reserve capacity. Archiving keeps the usage.</p>
      {plan.annual_cents!=null&&<p className="mt-2">{money(plan.annual_cents)} USD per year
        {plan.extra_cents>0 && " · "+money(plan.extra_cents)+" per extra document, billed monthly"}</p>}
      {threshold&&!plan.expired&&<p role="status" className="mt-4 font-semibold text-amber-300">{threshold}% of included documents used.
        {threshold===100 && plan.extra_cents>0 ? " Additional usage is now billable." : " Review your plan before your next upload."}</p>}
      <Link className="mr-5 mt-4 inline-block underline" href="/pricing">Compare plans</Link>
      {plan.owner && <button disabled={busy||plan.requested} onClick={requestUpgrade} className="mt-5 font-semibold bg-amber-300 text-blue-950 px-4 py-2 rounded-lg">{plan.requested?"Upgrade requested · awaiting review":"Request a plan upgrade"}</button>}
    </section>
    {plan.owner&&<Statements bills={plan.bills} tenant={plan.tenant_id}/>}
    <p role="status">{message||error}</p>
    <div className="grid md:grid-cols-2 gap-5">
      <section className="rounded-2xl bg-white p-6 border border-slate-200">
        <h2 className="font-semibold text-xl mb-4">{plan.expired?"Existing records":"Get started"}</h2>
        {plan.expired?<div className="flex gap-5"><Link href="/documents">Documents</Link><Link href="/vouchers">Vouchers</Link></div>:
        steps.map(([label,url],i)=><Link key={url} className="block py-3 border-b border-slate-100 hover:text-blue-700" href={url}><strong className="text-blue-700 mr-3">{i+1}</strong>{label}</Link>)}
        <Link href="/workspace-demo" className="inline-block text-blue-700 mt-5 underline">Try the sample company</Link>
      </section>
      {plan.owner&&!plan.expired&&<form onSubmit={staff} className="rounded-2xl bg-white p-6 border border-slate-200 space-y-4">
        <h2 className="font-semibold text-xl">Add a staff member</h2>
        <p className="text-sm">Your account uses one seat. This creates an active staff login immediately.</p>
        <label className="block">Full name<input required className="border rounded-lg p-2 w-full" name="full_name"/></label>
        <label className="block">Business email<input required type="email" className="border rounded-lg p-2 w-full" name="email"/></label>
        <label className="block">Password<input required minLength={12} autoComplete="new-password" type="password" className="border rounded-lg p-2 w-full" name="password"/></label>
        <button disabled={busy} className="rounded-lg p-3 bg-blue-700 text-white">Create staff account</button>
      </form>}
    </div>
  </main>
}