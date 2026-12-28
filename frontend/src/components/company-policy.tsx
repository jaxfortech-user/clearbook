"use client";
import {useEffect,useState,useRef} from "react";
import {api} from "@/lib/api";

type Policy = {currency:string;tax_registered:boolean|null;vat_rate:number|null;
  capitalization_threshold:number|null;inventory_tracking:boolean|null};
type Saved = {evidence_version:string;company_guid:string|null;revision:number;policy:Partial<Policy>;suggestions?:Partial<Policy>;
  effective_policy?:Partial<Policy>;sources?:Record<string,string>;unresolved?:string[];conflicts?:string[];
  reasons?:Record<string,string>;previous?:Record<string,{at:string;value:boolean|string|number}>;
  tally_trace?:{returned_fields?:string[];synced_at?:string};
  candidates?:{vat_rate?:number};provenance?:Record<string,{at?:string}>;
  rate_evidence?:{currencies?:Record<string,number>;issuer_rates?:Record<string,number>;issues?:Record<string,number>;
    sources?:Array<{document_id:string;file_name?:string;role:string;currency?:string;rates?:number[];methods?:string[];observed_at?:string;issue?:string}>;
    multiple_rates?:boolean;different_issuer_rates?:string[];reason?:string;rates:Record<string,number>;documents_checked:number;truncated:boolean;corroborated:boolean}};
const labels:Record<string,string>={currency:"Currency",tax_registered:"VAT registration",
  inventory_tracking:"Inventory tracking",vat_rate:"Standard VAT rate",capitalization_threshold:"Capitalization threshold"};
export function CompanyPolicy({client,onSaved}:{client:string;onSaved:()=>void}) {
  const dirty=useRef(false);
  const version=useRef("");
  const [changed,setChanged]=useState(false);
  type Health={generation?:string;connector:string;tally?:string;heartbeat_seconds?:number;pause_seconds:number};
  const [health,setHealth]=useState<Health>();
  useEffect(()=>{
    let active=true;
    let timer:ReturnType<typeof setTimeout>;
    async function check(){
      if(!document.hidden){
        try {
          const result=await api.get<Health>("/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/discovery-health");
          if(active)setHealth(result);
        } catch {if(active)setHealth(undefined);}
      }
      if(active)timer=setTimeout(check,15000);
    }
    void check();
    return ()=>{active=false;clearTimeout(timer);};
  },[client]);
  const [saved,setSaved]=useState<Saved>();
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  useEffect(()=>{
    let active=true;
    api.get<Saved>("/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/accounting-policy")
      .then(r=>{
        if(!active)return;
        if(dirty.current){setChanged(version.current!==r.evidence_version);return;}
        version.current=r.evidence_version;
        setSaved(r);
      }).catch(()=>{if(active)setError("Could not load company policies.");});
    return ()=>{active=false;};
  },[client,health?.generation]);
  async function save(form:FormData) {
    if(!saved?.company_guid)return;
    setBusy(true);setError("");
    const tri=(key:string)=>form.get(key)==="yes"?true:form.get(key)==="no"?false:null;
    const num=(key:string)=>form.get(key)===""?null:Number(form.get(key));
    try {
      await api.put<{revision:number;policy:Policy}>(
        "/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/accounting-policy",
        {company_guid:saved.company_guid,evidence_version:saved.evidence_version,expected_revision:saved.revision,confirmed:form.get("confirm")==="on",
          currency:form.get("currency"),tax_registered:tri("tax"),vat_rate:num("rate"),
          capitalization_threshold:num("threshold"),inventory_tracking:tri("inventory")});
      onSaved();
      try {
        const refreshed=await api.get<Saved>("/api/v1/clients/"+encodeURIComponent(client)+"/tally-setup/accounting-policy");
        setSaved(refreshed);
      } catch {setError("Policy approved. Reload to see the updated settings.");}
    } catch(e) {setError(e instanceof Error?e.message:"Policy approval failed.");}
    finally {setBusy(false);}
  }
  const values=saved?.effective_policy||saved?.policy||saved?.suggestions;
  const evidence=saved?.rate_evidence;
  const counts=(items?:Record<string,number>,suffix="")=>Object.entries(items||{}).map(([key,n])=>key+suffix+" ("+n+")").join(", ");
  return <details className="my-3 rounded-lg border bg-white p-3">
    <summary className="cursor-pointer font-semibold">Company accounting policy · {saved?.revision ? "Approved" : "Discovery"}</summary>
    <p className="text-sm">Connector {health?.connector||"status unavailable"}
      {health?.tally && " / Tally "+health.tally}
      {health?.heartbeat_seconds!=null && " / Last heartbeat "+health.heartbeat_seconds+"s ago"}
      {!!health?.pause_seconds && " / Requests paused for "+health.pause_seconds+"s"}</p>
    {error&&<p role="alert">{error}</p>}
    {!!saved?.conflicts?.length&&<p role="alert">Tally conflicts with approved policy for {saved.conflicts.join(", ")}. Automatic writes are paused until reviewed.</p>}
    {saved?.company_guid&&<div className="my-2 text-sm">
      <p>Settings are populated automatically from verified Tally facts and approved policy.</p>
      {Object.entries(saved.sources||{}).map(([key,source])=><p key={key}>{labels[key]||key} {String(values?.[key as keyof Policy])} &middot; {source==="approved_policy"?"Approved policy":"Verified Tally"}
        {saved.provenance?.[key]?.at && " / "+new Date(saved.provenance[key].at!).toLocaleString()}</p>)}
      {saved.unresolved?.map(k=>{
        const old=saved.previous?.[k];
        return <p key={k}><strong>{labels[k]||k}</strong> {saved.reasons?.[k]||"Evidence or approval needed."}
          {old && <span> Previously verified {String(old.value)} on {new Date(old.at).toLocaleString()} (history only).</span>}</p>;
      })}
      {evidence&&<section className="my-3 rounded-lg bg-slate-50 p-3" aria-label="Document evidence">
        <h4 className="font-semibold">Document evidence from {evidence.documents_checked} documents{evidence.truncated?" (recent sample)":""}</h4>
        <p>Transaction currencies {counts(evidence.currencies)||"unverified"}. The company base currency requires separate verification.</p>
        <p>Reconciled VAT rates {counts(evidence.rates,"%")||"unavailable"}</p>
        <p>Company-issued documents {counts(evidence.issuer_rates,"%")||"without verified rates"}</p>
        {evidence.reason&&<p>{evidence.reason}</p>}
        {evidence.corroborated&&<p>The company rate appears on issued documents.</p>}
        {evidence.multiple_rates&&<p>Multiple VAT rates appear in this sample. Check the tax treatment before selecting a standard rate.</p>}
        {!!evidence.different_issuer_rates?.length&&<p role="alert">Issued documents show {evidence.different_issuer_rates.join("% and ")}%. Check for different tax treatments.</p>}
        {saved.candidates?.vat_rate!=null&&<p>Issued documents suggest {saved.candidates.vat_rate}%. Confirm the applicable standard rate before approval.</p>}
        <details><summary className="cursor-pointer">Sources and exclusions</summary>
          {saved.tally_trace?.synced_at&&<p>Tally snapshot {new Date(saved.tally_trace.synced_at).toLocaleString()} / Fields returned {saved.tally_trace.returned_fields?.join(", ")||"unavailable"}</p>}
          {Object.entries(evidence.issues||{}).map(([issue,count])=><p key={issue}>{issue.replaceAll("_"," ")} ({count})</p>)}
          <ul className="max-h-64 overflow-y-auto">{evidence.sources?.map(s=><li key={s.document_id} className="border-t py-1">
            {s.file_name||s.document_id} / {s.role} {s.currency} {s.rates?.map(r=>r+"%").join(", ")} {s.methods?.join(", ")}{" "}
            {s.issue?.replaceAll("_"," ")} {s.observed_at&&new Date(s.observed_at).toLocaleString()}
          </li>)}</ul>
        </details>
      </section>}
      {changed&&<p role="alert">Checks changed during editing. Reload to review the latest evidence before approving.</p>}
    </div>}
    {!saved?.company_guid?<p>Verify the Tally company before approving a policy.</p>:
    <details open={!!saved.unresolved?.length||!!saved.conflicts?.length}>
    <summary className="cursor-pointer">Review or amend policy</summary>
    <form onChange={()=>{dirty.current=true;}} key={`${saved.company_guid}:${saved.revision}:${JSON.stringify(values)}`} className="grid gap-3" onSubmit={e=>{e.preventDefault();void save(new FormData(e.currentTarget));}}>
      <label>Currency code <input className="border p-1" name="currency" required pattern="[A-Z]{3}" maxLength={3} defaultValue={values?.currency||""}/></label>
      {([["tax","Registered for VAT or equivalent?",values?.tax_registered],
         ["inventory","Track inventory?",values?.inventory_tracking]] as const).map(([key,label,value])=>
        <label key={key}>{label} <select name={key} className="border p-1" defaultValue={value==null?"":value?"yes":"no"}>
          <option value="">Unknown</option><option value="yes">Yes</option><option value="no">No</option></select></label>)}
      <label>Applicable standard tax rate (%) <input name="rate" type="number" min="0" max="100" step="any" className="border p-1" defaultValue={values?.vat_rate??""}/></label>
      <label>Capitalization threshold in company currency <input name="threshold" type="number" min="0" step="any" className="border p-1" defaultValue={values?.capitalization_threshold??""}/></label>
      <label><input type="checkbox" name="confirm" required/> I have verified these company settings.</label>
      <button className="rounded bg-blue-700 p-2 text-white" disabled={busy||changed||!!saved.conflicts?.length}>Approve policy</button>
    </form></details>}
  </details>;
}
