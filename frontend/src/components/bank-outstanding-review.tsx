"use client";
import { Button } from "@/components/ui/button";
import { useState } from "react";
import { api, uploadDocument } from "@/lib/api";

export function BankOutstandingReview({ rec, onChange }: { rec:any; onChange:(data:any)=>void }) {
  const [edits,setEdits]=useState<Record<string,any>>({}),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const [opening,setOpening]=useState(rec.summary?.opening_balance == null ? "" : String(rec.summary.opening_balance));
  const bridge=rec.book_reconciliation;
  if(!bridge)return null;
  async function act(work:()=>Promise<void>){setBusy(true);setError("");try{await work();}catch(e){setError(e instanceof Error?e.message:"Review failed");}finally{setBusy(false);}}
  return <section style={{margin:"16px 28px",padding:16,border:"1px solid #cbd5e1",background:"white"}}>
    <h3>Books and statement reconciliation</h3>
    {rec.summary?.opening_balance == null && <label>Confirm the statement's opening balance <input type="number" value={opening} onChange={e=>setOpening(e.target.value)}/><Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy||opening===""||!Number.isFinite(Number(opening))} onClick={()=>void act(async()=>onChange(await api.patch(`/api/v1/bank-reconciliation/${rec.id}`,{opening_balance:opening})))}>Save reviewed opening balance</Button></label>}
    {!bridge.available?<p role="alert">{bridge.error}</p>:<>
      <p>Book balance AED {bridge.book_balance?.toFixed(2)} · Statement AED {bridge.statement_balance?.toFixed(2)} · Unexplained difference AED {bridge.variance?.toFixed(2)}</p>
      <p>Attach evidence and explain each outstanding payment or deposit. These entries remain in the books while awaiting bank clearance.</p>
      {bridge.outstanding.map((item:any)=>{const row=edits[item.voucher_id]||item;return <div key={item.voucher_id} style={{padding:10,borderBottom:"1px solid #ddd"}}>
        <strong>{item.reference||item.voucher_id} · {item.date} · AED {Math.abs(item.movement).toFixed(2)} · {item.kind.replaceAll("_"," ")}</strong>
        <input aria-label="Outstanding item explanation" placeholder="Reason this item has not cleared" value={row.reason||""} disabled={busy||rec.status==="completed"} onChange={e=>setEdits({...edits,[item.voucher_id]:{...row,reason:e.target.value}})}/>
        <input aria-label="Outstanding item supporting evidence" type="file" disabled={busy||rec.status==="completed"} onChange={e=>{const f=e.target.files?.[0];if(f)void act(async()=>{const doc=await uploadDocument(f,rec.client_id);setEdits(old=>({...old,[item.voucher_id]:{...row,source_document_id:doc.id}}));});}}/>
        <span>{row.source_document_id?"Evidence attached":"Evidence required"}</span>
      </div>;})}
      {!!bridge.outstanding.length&&<Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={busy||rec.status==="completed"} onClick={()=>void act(async()=>{
        const rows=bridge.outstanding.map((item:any)=>{const row=edits[item.voucher_id]||item;return {voucher_id:item.voucher_id,source_document_id:row.source_document_id||"",reason:row.reason||""};});
        onChange(await api.patch(`/api/v1/bank-reconciliation/${rec.id}`,{reconciling_items:rows}));
      })}>Save outstanding-item evidence</Button>}
    </>}
    {error&&<p role="alert" style={{color:"#b91c1c"}}>{error}</p>}
  </section>;
}
