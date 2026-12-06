"use client";
import { Button } from "@/components/ui/button";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export function PeriodReadiness({ periodId, signedEvidence }: { periodId:string; signedEvidence?:Record<string,any> }) {
  const [data,setData]=useState<any>(signedEvidence && Object.keys(signedEvidence).length ? signedEvidence : null),[busy,setBusy]=useState(false),[error,setError]=useState("");
  async function check(){setBusy(true);setError("");try{setData(await api.get(`/api/v1/periods/${periodId}/comparison`));}catch(e){setError(e instanceof Error?e.message:"Period checks could not finish");}finally{setBusy(false);}}
  useEffect(()=>{if(signedEvidence&&Object.keys(signedEvidence).length)setData(signedEvidence);},[signedEvidence]);
  return <section style={{padding:16,background:"#f8fafc",border:"1px solid #cbd5e1",marginTop:12}}>
    <h3>Period checks before CA sign-off</h3>
    <p>Checks combine verified transactions, live Tally balances, bank statement coverage and outstanding-item evidence.</p>
    <Button variant="outline" className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy} onClick={()=>void check()}>{busy?"Checking accounting evidence…":"Check period readiness"}</Button>
    {error&&<p role="alert" style={{color:"#b91c1c"}}>{error}</p>}
    {data&&<><p>{data.ready_for_signoff?"Accounting checks passed. A separate CA reviewer can sign off.":"Resolve the following before sign-off."}</p>
      <ul>{(data.blocking_issues||[]).map((issue:string)=><li key={issue}>{issue}</li>)}</ul>
      {data.live_tally?.checked_at&&<small>Evidence checked: {new Date(data.live_tally.checked_at).toLocaleString()}</small>}
    </>}
  </section>;
}
