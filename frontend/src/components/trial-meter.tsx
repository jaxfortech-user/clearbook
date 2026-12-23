"use client";
import {useEffect,useState} from "react";
import Link from "next/link";
import {usePathname} from "next/navigation";
import {api} from "@/lib/api";

export interface Plan {
  tenant_id:string; plan:string; end:string; expired:boolean; suspended:boolean; requested:boolean;
  documents:number; pages:number; used:number; pending:number; pages_allocated:number;
  clients:number; seats:number; annual_cents:number|null; active_clients:number; extra_cents:number; bills?:import("./usage-statement").Bill[]; owner?:boolean;
}

export function usePlan(){
  const path=usePathname();
  const [plan,setPlan]=useState<Plan|null>();
  const [error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    function refresh(){
      if(document.hidden)return;
      api.get<Plan|null>("/api/v1/subscription").then(value=>{
        if(active){setPlan(value);setError("")}
      }).catch(e=>{if(active)setError(e.message)});
    }
    refresh();
    const timer=setInterval(refresh,30000);
    document.addEventListener("visibilitychange",refresh);
    return ()=>{active=false;clearInterval(timer);document.removeEventListener("visibilitychange",refresh)};
  },[path]);
  return {plan,setPlan,error};
}

export function TrialMeter(){
  const {plan,error}=usePlan();
  const [now,setNow]=useState(0);
  useEffect(()=>{const tick=()=>setNow(Date.now());const id=setInterval(tick,60000);const first=setTimeout(tick,0);return()=>{clearTimeout(first);clearInterval(id)}},[]);
  if(error)return <p role="alert" className="text-xs text-amber-200 p-3">{error}</p>;
  if(!plan)return null;
  const days=Math.ceil((Date.parse(plan.end)-now)/86400000);
  const remaining=Math.max(0,plan.documents-plan.used-plan.pending);
  return <Link href="/workspace" className="block mx-3 my-2 p-3 rounded-xl bg-white/10 text-white text-xs">
    <div className="flex justify-between font-semibold capitalize"><span>{plan.plan==="trial"?"Free trial":plan.plan}</span>
      <span className="text-amber-300">{plan.expired||days<=0?"Read-only":now?days+"d left":""}</span></div>
    {plan.documents>0 && <progress className="my-1 w-full accent-amber-400" max={plan.documents} value={plan.used+plan.pending}/>}
    <div>{plan.used} processed · {plan.pending} pending</div>
    <div>{plan.documents ? remaining+" included documents left" : "Unlimited documents"}</div>
    <div className="mt-1 text-amber-300 font-semibold">{plan.requested?"Upgrade requested":plan.owner?"Manage & upgrade":"View plan"}</div>
  </Link>;
}
