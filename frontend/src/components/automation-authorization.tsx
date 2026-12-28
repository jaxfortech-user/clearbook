"use client";
import {useEffect,useState} from "react";
import {api} from "@/lib/api";

type Status={active:boolean;expires_at:string|null;specs:{name?:string;group?:string;party_kind?:string;future?:boolean}[]};
const groups=["Direct Expenses","Indirect Expenses","Direct Incomes","Indirect Incomes","Sales Accounts","Purchase Accounts"];
export function AutomationAuthorization({client,generation,names}:{client:string;generation:string;names:string[]}) {
  const [status,setStatus]=useState<Status>(),[confirmed,setConfirmed]=useState(false);
  const [future,setFuture]=useState<string[]>([]);
  const [parties,setParties]=useState<string[]>([]);
  const [exact,setExact]=useState(false);
  const [message,setMessage]=useState(""),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const path="/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/automation-authorization";
  useEffect(()=>{
    let live=true;
    api.get<Status>(path).then(s=>{if(live)setStatus(s);}).catch(()=>{if(live)setError("Authorization status unavailable.");});
    return ()=>{live=false;};
  },[path,generation]);
  useEffect(()=>{setConfirmed(false);},[generation,names.join("\n"),future,parties,exact]);
  useEffect(()=>{setFuture([]);setParties([]);setExact(false);},[client]);
  async function authorize(){
    if(!confirmed||(!(exact&&names.length)&&!future.length&&!parties.length))return;
    setBusy(true);setError("");setMessage("");
    try {
      await api.post(path,{generation_key:generation,names:exact?names:[],future_groups:future,party_kinds:parties,confirmed:true});
      setStatus(await api.get<Status>(path));setConfirmed(false);
      setMessage("Authorization saved. Eligible ledger creation will run in the background.");
    }catch(e){setError(e instanceof Error?e.message:"Authorization failed.");}
    finally{setBusy(false);}
  }
  async function revoke(){
    setBusy(true);setError("");
    try{await api.delete(path);setStatus(await api.get<Status>(path));setMessage("Authorization revoked.");}
    catch(e){setError(e instanceof Error?e.message:"Revocation failed.");}
    finally{setBusy(false);}
  }
  return <details className="my-3 rounded-lg border bg-white p-3">
    <summary className="cursor-pointer font-semibold">Automatic ledger authorization</summary>
    {status?.active&&<div><p>Active until {status.expires_at}. {status.specs.map(s=>s.future?`Future ${s.group||s.party_kind}`:s.name).join(", ")}</p>
      <button disabled={busy} onClick={()=>void revoke()} className="underline">Revoke authorization</button></div>}
    <p>Authorize eligible masters for 30 days. Select groups or party roles to include future evidence-backed creations. Policy changes invalidate authorization. Bank, cash, tax, asset and inventory creation require separate review. Posting is excluded.</p>
    <p>Eligible selected ledgers: {names.join(", ")||"None"}</p>
    <label><input type="checkbox" checked={exact} disabled={!names.length} onChange={e=>setExact(e.target.checked)}/> Include these exact ledgers</label>
    <fieldset><legend>Allow future eligible ledgers in these groups</legend>{groups.map(g=><label key={g} className="block">
      <input type="checkbox" checked={future.includes(g)} onChange={e=>setFuture(v=>e.target.checked?[...v,g]:v.filter(x=>x!==g))}/> {g}</label>)}</fieldset>
    <fieldset><legend>Allow future verified parties</legend>{["customer","supplier"].map(k=><label key={k} className="block">
      <input type="checkbox" checked={parties.includes(k)} onChange={e=>setParties(v=>e.target.checked?[...v,k]:v.filter(x=>x!==k))}/> {k}</label>)}</fieldset>
    <label><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> I authorize these selections for the connected company.</label>
    <button disabled={busy||!confirmed||(!(exact&&names.length)&&!future.length&&!parties.length)} onClick={()=>void authorize()} className="ml-2 rounded bg-blue-700 p-2 text-white">Save authorization</button>
    {message&&<p role="status">{message}</p>}{error&&<p role="alert">{error}</p>}
  </details>;
}
