"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";

type Counts = {
  compared:number; token_delta:number; attempts:number; retries:number; failures:number; flagged:number; corrections:number;
  field_count:number; unmatched:number; input_tokens:number; output_tokens:number;
  text_routes:number; ai_usd:number; ocr_pages:number; ocr_usd:number; unpriced:number;
};
type Row = Counts & {firm:string; plan?:string; monthly_fee?:number|null; id?:string};
type Report = {reviewed:number; unchanged:number; total:Counts; count:number; firms:Row[]; documents:Row[]; budget:number|null};
const money = (n:number) => n.toLocaleString("en-US",{style:"currency",currency:"USD",maximumFractionDigits:5});
const cost = (r:Counts) => r.ai_usd + r.ocr_usd;

function Breakdown({rows, documents=false}:{rows:Row[]; documents?:boolean}) {
  return <div style={{overflowX:"auto",margin:"12px 0 24px"}}>
    <table style={{width:"100%",textAlign:"left",whiteSpace:"nowrap",fontSize:13,borderSpacing:12}}>
      <thead><tr>{[documents?"Document ID":"Firm / current plan","Runs","Retries","Failed","Flagged","Corrections","Text runs","Input tokens","Output tokens","OCR pages","AI USD","OCR USD",...(documents?[]:["Monthly fee less extraction"])].map(k=><th key={k}>{k}</th>)}</tr></thead>
      <tbody>{rows.map((r,i)=><tr key={r.id??i}>
        <td>{r.firm}<br/>{r.id??r.plan}</td>
        {[r.attempts,r.retries,r.failures,r.flagged,r.corrections,r.text_routes,r.input_tokens,r.output_tokens,r.ocr_pages].map((n,j)=><td key={j}>{n.toLocaleString()}</td>)}
        <td>{r.unpriced&&!r.ai_usd?"—*":money(r.ai_usd)+(r.unpriced?"*":"")}</td><td>{r.unpriced&&r.ocr_pages&&!r.ocr_usd?"—*":money(r.ocr_usd)+(r.unpriced?"*":"")}</td>
        {!documents&&<td>{r.unpriced||r.monthly_fee==null?"Unavailable":money(r.monthly_fee-cost(r))}</td>}
      </tr>)}</tbody>
    </table>
  </div>;
}

export default function Intelligence() {
  const [open,setOpen]=useState(false);
  const [month,setMonth]=useState("");
  const [offset,setOffset]=useState(0);
  const [data,setData]=useState<Report>();
  const [error,setError]=useState(false);
  useEffect(()=>{
    if(!open || !month) return;
    const controller=new AbortController();
    api.get<Report>(`/api/v1/tenants/intelligence?month=${month}&offset=${offset}`,controller.signal)
      .then(r=>{if(!controller.signal.aborted)setData(r)})
      .catch(()=>{if(!controller.signal.aborted)setError(true)});
    return ()=>controller.abort();
  },[open,month,offset]);
  function resetReport(){
    setData(undefined);
    setError(false);
  }
  const total=data?.total;
  return <details onToggle={event=>{
    const expanded = event.currentTarget.open;
    if (expanded && !month) setMonth(new Date().toISOString().slice(0,7));
    resetReport();
    setOpen(expanded);
  }} style={{padding:20,background:"white",color:"#192847",borderRadius:14,marginBottom:18,minWidth:0}}>
    <summary style={{fontWeight:700,cursor:"pointer"}}>Document intelligence · Quality and extraction costs</summary>
    <p><label>Reporting month (UTC) <input type="month" value={month} onChange={e=>{setMonth(e.target.value);setOffset(0);resetReport()}}/></label></p>
    {error?<p role="alert">Could not load extraction metrics.</p>:data&&total?
      <>
        <h2>{data.count} documents · {money(cost(total))} estimated spend {total.unpriced?"(partial)":""}</h2>
        {!!total.unpriced&&<p role="alert">* {total.unpriced} runs have incomplete rates or usage. Only known costs are included.</p>}
        {data.budget?<p role="status" style={{color:cost(total)>=data.budget*.8?"#9c4505":"inherit"}}>{cost(total)>=data.budget?"Budget exceeded":cost(total)>=data.budget*.8?"Budget warning":"Monthly budget"} · {money(data.budget)} · {(cost(total)*100/data.budget).toFixed(1)}% recorded</p>:<p>No monthly budget configured.</p>}
        {data.reviewed>0&&<p>{data.unchanged} of {data.reviewed} manually confirmed documents had no recorded edits this month ({(100*data.unchanged/data.reviewed).toFixed(1)}%).</p>}
        <p>{total.field_count-total.unmatched} of {total.field_count} checked values matched source text. Matches do not establish accounting accuracy.</p>
        <p>{total.text_routes} familiar layouts used text extraction. {total.compared ? <>{Math.abs(total.token_delta).toLocaleString()} estimated {total.token_delta>=0?"fewer":"extra"} tokens across {total.compared} runs compared with the average of verified vision runs on the same layout.</> : "Token savings require a comparable vision baseline."}</p>
        <Breakdown rows={data.firms}/>
        <p>Monthly fee uses the current annual price divided by 12. It excludes overages and other costs. Retries count repeat runs within the month. Corrections count recorded edits after extraction.</p>
        <h3>Usage by document</h3>
        <Breakdown rows={data.documents} documents/>
        <button disabled={!offset} onClick={()=>{resetReport();setOffset(offset-50)}}>Previous</button> {data.count?offset+1:0}–{offset+data.documents.length} of {data.count} <button disabled={offset+50>=data.count} onClick={()=>{resetReport();setOffset(offset+50)}}>Next</button>
      </>:<p role="status">{month?"Loading usage…":"Select a month."}</p>}
  </details>;
}
