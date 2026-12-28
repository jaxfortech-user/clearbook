"use client";
import {useEffect,useState} from "react";
import {api} from "@/lib/api";

type Status={active:boolean;expires_at:string|null;specs:{name:string;group:string}[]};
export function AutomationAuthorization({client,generation,names}:{client:string;generation:string;names:string[]}) {
  const [status,setStatus]=useState<Status>(),[confirmed,setConfirmed]=useState(false);
  const [message,setMessage]=useState(""),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const path="/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/automation-authorization";
  useEffect(()=>{
    let live=true;
    api.get<Status>(path).then(s=>{if(live)setStatus(s);}).catch(()=>{if(live)setError("Authorization status unavailable.");});
    return ()=>{live=false;};
  },[path,generation]);
  useEffect(()=>{setConfirmed(false);},[generation,names.join("\n")]);
  async function authorize(){
    if(!confirmed||!names.length)return;
    setBusy(true);setError("");setMessage("");
    try {
      await api.post(path,{generation_key:generation,names,confirmed:true});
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
    {status?.active&&<div><p>Active until {status.expires_at}. {status.specs.map(s=>s.name).join(", ")}</p>
      <button disabled={busy} onClick={()=>void revoke()} className="underline">Revoke authorization</button></div>}
    <p>Authorize exact eligible ledger names and groups for 30 days. Changing the company policy invalidates this authorization. Bank, cash, asset and inventory creation require separate review. Posting is excluded.</p>
    <p>Eligible selected ledgers: {names.join(", ")||"None"}</p>
    <label><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> I authorize automatic creation of these ledgers in the connected company.</label>
    <button disabled={busy||!confirmed||!names.length} onClick={()=>void authorize()} className="ml-2 rounded bg-blue-700 p-2 text-white">Authorize selected ledgers</button>
    {message&&<p role="status">{message}</p>}{error&&<p role="alert">{error}</p>}
  </details>;
}
