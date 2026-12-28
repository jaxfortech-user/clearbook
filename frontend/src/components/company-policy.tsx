"use client";
import {useEffect,useState} from "react";
import {api} from "@/lib/api";

type Policy = {currency:string;tax_registered:boolean|null;vat_rate:number|null;
  capitalization_threshold:number|null;inventory_tracking:boolean|null};
type Saved = {company_guid:string|null;revision:number;policy:Partial<Policy>;suggestions?:Partial<Policy>;conflicts?:string[]};
export function CompanyPolicy({client,onSaved}:{client:string;onSaved:()=>void}) {
  const [saved,setSaved]=useState<Saved>();
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  useEffect(()=>{
    let active=true;
    api.get<Saved>("/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/accounting-policy")
      .then(r=>{if(active)setSaved(r);}).catch(()=>{if(active)setError("Could not load company policies.");});
    return ()=>{active=false;};
  },[client]);
  async function save(form:FormData) {
    if(!saved?.company_guid)return;
    setBusy(true);setError("");
    const tri=(key:string)=>form.get(key)==="yes"?true:form.get(key)==="no"?false:null;
    const num=(key:string)=>form.get(key)===""?null:Number(form.get(key));
    try {
      const result=await api.put<{revision:number;policy:Policy}>(
        "/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/accounting-policy",
        {company_guid:saved.company_guid,expected_revision:saved.revision,confirmed:form.get("confirm")==="on",
          currency:form.get("currency"),tax_registered:tri("tax"),vat_rate:num("rate"),
          capitalization_threshold:num("threshold"),inventory_tracking:tri("inventory")});
      setSaved({...saved,...result});onSaved();
    } catch(e) {setError(e instanceof Error?e.message:"Policy approval failed.");}
    finally {setBusy(false);}
  }
  const values=saved?.revision?saved.policy:{...saved?.suggestions,...saved?.policy};
  return <details className="my-3 rounded-lg border bg-white p-3">
    <summary className="cursor-pointer font-semibold">Company accounting policy ? {saved?.revision ? "Verified" : "Setup"}</summary>
    {error&&<p role="alert">{error}</p>}
    {!!saved?.conflicts?.length&&<p role="alert">Tally conflicts with approved policy for {saved.conflicts.join(", ")}. Automatic writes are paused until reviewed.</p>}
    {!saved?.company_guid?<p>Verify the Tally company before approving a policy.</p>:
    <form key={`${saved.company_guid}:${saved.revision}`} className="grid gap-3" onSubmit={e=>{e.preventDefault();void save(new FormData(e.currentTarget));}}>
      {!saved.revision&&Object.keys(saved.suggestions||{}).length>0&&<p>Values filled from the verified Tally company export. Confirm them before approval.</p>}
      <label>Currency code <input className="border p-1" name="currency" required pattern="[A-Z]{3}" maxLength={3} defaultValue={values?.currency||""}/></label>
      {([["tax","Registered for VAT or equivalent?",values?.tax_registered],
         ["inventory","Track inventory?",values?.inventory_tracking]] as const).map(([key,label,value])=>
        <label key={key}>{label} <select name={key} className="border p-1" defaultValue={value==null?"":value?"yes":"no"}>
          <option value="">Unknown</option><option value="yes">Yes</option><option value="no">No</option></select></label>)}
      <label>Applicable standard tax rate (%) <input name="rate" type="number" min="0" max="100" step="any" className="border p-1" defaultValue={values?.vat_rate??""}/></label>
      <label>Capitalization threshold in company currency <input name="threshold" type="number" min="0" step="any" className="border p-1" defaultValue={values?.capitalization_threshold??""}/></label>
      <label><input type="checkbox" name="confirm" required/> I have verified these company settings.</label>
      <button className="rounded bg-blue-700 p-2 text-white" disabled={busy}>Approve policy</button>
    </form>}
  </details>;
}
