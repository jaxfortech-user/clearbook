"use client";
import { Button } from "@/components/ui/button";
import { useEffect, useRef, useState } from "react";
import { api, uploadDocument } from "@/lib/api";
import { parseInventoryImport } from "@/lib/inventory-import";

export function VatWorkpaper({ periodId, clientId, start, end, onChange }: { periodId:string; clientId:string; start:string; end:string; onChange?:()=>void }) {
  const [data,setData]=useState<any>(null), [error,setError]=useState(""), [busy,setBusy]=useState(false);
  const [from,setFrom]=useState(start), [to,setTo]=useState(end);
  const [input,setInput]=useState(""), [output,setOutput]=useState(""), [note,setNote]=useState("");
  const [rules,setRules]=useState<any[]>([]), [ack,setAck]=useState(""), [ackDoc,setAckDoc]=useState("");
  const [analysis,setAnalysis]=useState<any>(null);
  const [emirate,setEmirate]=useState("");
  const [recommendationBoxes,setRecommendationBoxes]=useState<Record<string,number>>({});
  const [pendingEmirateRules,setPendingEmirateRules]=useState<any[]>([]);
  const [manualBoxes,setManualBoxes]=useState<Record<string,string>>({});
  const [manualFields,setManualFields]=useState<Record<string,"amount"|"vat">>({});
  const [loaded,setLoaded]=useState(false), [draftSaveState,setDraftSaveState]=useState<"saved"|"saving"|"error">("saved");
  const saveQueue=useRef<Promise<unknown>>(Promise.resolve());
  const autoAnalyzed=useRef(false);
  const root=`/api/v1/periods/${periodId}`;
  function apiMappings(rows:any[]){
    const unique=new Map<string,any>();
    for(const row of rows){
      const {ledger_name,box,field,voucher_id,normal_balance,emirate}=row;
      const key=`${ledger_name.trim().toLowerCase()}|${voucher_id||""}|${box}|${field}`;
      const existing=unique.get(key);
      unique.set(key,{
        ledger_name:existing?.ledger_name||ledger_name.trim(),box,field,
        ...(voucher_id?{voucher_id}:{}),
        ...(normal_balance||existing?.normal_balance?{normal_balance:normal_balance||existing.normal_balance}:{}),
        ...(emirate||existing?.emirate?{emirate:emirate||existing.emirate}:{})
      });
    }
    return [...unique.values()];
  }
  useEffect(()=>{ let active=true; api.get<any>(root+"/vat").then(async d=>{
    if(!active)return; setData(d);
    const company=await api.get<any>(`/api/v1/clients/${clientId}/tally-setup`);
    if(!active)return;
    const draft=d.evidence?.draft_configuration;
    const prepared=d.evidence?.configuration;
    const saved=company.setup?.vat_configuration;
    const config=draft||prepared;
    if(config){
      if(config.return_start)setFrom(config.return_start); if(config.return_end)setTo(config.return_end);
      setInput(config.input_ledger||""); setOutput(config.output_ledger||""); setNote(config.review_note||"");
      setRules(config.mappings||[]); setEmirate(config.emirate||config.mappings?.find((row:any)=>row.box===1)?.emirate||"");
      setRecommendationBoxes(config.recommendation_boxes||{}); setManualBoxes(config.manual_boxes||{}); setManualFields(config.manual_fields||{});
    } else if(saved?.company_guid===company.setup?.company_guid){
      setInput(saved.input_ledger||""); setOutput(saved.output_ledger||""); setRules(saved.mappings||[]);
    }
    setLoaded(true);
  }).catch(e=>{if(active){setError(e.message);setLoaded(true);}}); return()=>{active=false;}; },[root,clientId]);
  async function act(work:()=>Promise<void>){setBusy(true);setError("");try{await work();onChange?.();}catch(e){setError(e instanceof Error?e.message:"VAT workpaper failed");}finally{setBusy(false);}}
  async function refreshTally(){
    const result=await api.post<any>(root+"/vat/analyze",{});
    setAnalysis(result);
    setRecommendationBoxes(current=>Object.keys(current).length?current:Object.fromEntries((result.recommendations||[]).map((row:any)=>[row.ledger_name,row.box])));
    const automatic=result.auto_classifications||[];
    const emirateRules=automatic.filter((row:any)=>row.requires_emirate||row.box===1);
    setPendingEmirateRules(emirateRules);
    const readyRules=automatic.filter((row:any)=>!row.requires_emirate&&row.box!==1);
    setRules(current=>apiMappings([...readyRules,...current]));
    if(result.input_ledger)setInput(current=>current||result.input_ledger);
    if(result.output_ledger)setOutput(current=>current||result.output_ledger);
  }
  useEffect(()=>{
    if(!loaded||autoAnalyzed.current||data?.status==="SUBMITTED")return;
    autoAnalyzed.current=true;
    void act(async()=>refreshTally());
  // Run one read-only Tally refresh after saved settings have been restored.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[loaded]);
  useEffect(()=>{
    if(!loaded||data?.status==="SUBMITTED")return;
    setDraftSaveState("saving");
    const timer=window.setTimeout(()=>{
      const draft={return_start:from,return_end:to,input_ledger:input,output_ledger:output,mappings:apiMappings(rules),review_note:note,
        emirate,recommendation_boxes:recommendationBoxes,manual_boxes:manualBoxes,manual_fields:manualFields};
      setDraftSaveState("saving");
      saveQueue.current=saveQueue.current.catch(()=>undefined).then(()=>api.put(root+"/vat/configuration",draft))
        .then(()=>setDraftSaveState("saved"),()=>setDraftSaveState("error"));
    },700);
    return()=>window.clearTimeout(timer);
  },[loaded,root,from,to,input,output,rules,note,emirate,recommendationBoxes,manualBoxes,manualFields,data?.status]);
  async function prepareFromTally(mappedRules:any[], start=from, finish=to, inputLedger=input, outputLedger=output, preparationNote=note){
    const result=await api.patch<any>(root+"/vat",{configuration:{return_start:start,return_end:finish,input_ledger:inputLedger,output_ledger:outputLedger,mappings:apiMappings(mappedRules),review_note:preparationNote||"Prepared automatically from verified Tally vouchers; CA approval remains separate."}});
    setData(result);
  }
  function prepareIfReviewed(result:any, mappedRules:any[]){
    const unresolved=(result?.unresolved||[]).some((item:any)=>!mappedRules.some((rule:any)=>rule.ledger_name.toLowerCase()===item.ledger_name.toLowerCase()));
    const recommendations=(result?.recommendations||[]).some((item:any)=>item.requires_source_review||!mappedRules.some((rule:any)=>rule.ledger_name.toLowerCase()===item.ledger_name.toLowerCase()&&rule.field===item.field));
    const missingEmirate=(result?.auto_classifications||[]).some((item:any)=>(item.requires_emirate||item.box===1)&&!mappedRules.some((rule:any)=>rule.ledger_name.toLowerCase()===item.ledger_name.toLowerCase()&&rule.box===item.box&&rule.field===item.field&&rule.emirate));
    if(result&&!unresolved&&!recommendations&&!missingEmirate&&!data?.evidence?.fingerprint){
      void act(async()=>prepareFromTally(mappedRules,result.from,result.to,result.input_ledger||input,result.output_ledger||output,note));
    }
  }
  return <section style={{padding:16,background:"#fff",border:"1px solid #cbd5e1",marginTop:12}}>
    <h3>VAT return workpaper · {data?.status || "Loading"} <span role="status" style={{fontSize:12,fontWeight:400,color:draftSaveState==="error"?"#b91c1c":"#64748b"}}>{draftSaveState==="saving"?"· Saving settings…":draftSaveState==="error"?"· Settings not saved":"· Settings saved"}</span></h3>
    <p>Use the complete configured tax period. Accounting months must be signed off before an authorised CA approves this return. The same CA may prepare and approve; both actions are recorded. Submission is recorded only with the external filing acknowledgement.</p>
    {error&&<p role="alert" style={{color:"#b91c1c"}}>{error}</p>}
    <fieldset disabled={busy||data?.status==="SUBMITTED"} style={{display:"grid",gap:10}}>
      <Button type="button" disabled={busy} onClick={()=>void act(async()=>refreshTally())}>Refresh from Tally and reuse saved mappings</Button>
      {analysis&&<div role="status" style={{padding:12,background:"#f8fafc",border:"1px solid #cbd5e1"}}>
        <strong>{analysis.voucher_count} live Tally vouchers reviewed for {analysis.from} to {analysis.to}.</strong>
        <p>Saved rules, party and cash/bank exclusions, and {analysis.auto_classified_count||0} evidence-backed ledger classifications were applied automatically where possible. Box 1 matches are added when you select the reporting emirate. {(analysis.unresolved.length+(analysis.recommendations?.length||0))} items still need review.</p>
        {(analysis.unresolved.length>0||analysis.recommendations?.some((row:any)=>row.field==="amount")||pendingEmirateRules.length>0)&&<label>Reporting emirate for any Box 1 supplies <select value={emirate} onChange={e=>{
          const value=e.target.value; setEmirate(value); setError("");
          if(value){
            const pendingNames=new Set(pendingEmirateRules.map((row:any)=>row.ledger_name.toLowerCase()));
            const updated=rules.map((row:any)=>row.box===1&&pendingNames.has(row.ledger_name.toLowerCase())?{...row,emirate:value}:row);
            const keys=new Set(updated.map((row:any)=>`${row.ledger_name.toLowerCase()}|${row.box}|${row.field}|${row.voucher_id||""}`));
            const additions=pendingEmirateRules.map((row:any)=>({...row,emirate:value}));
            const nextRules=[...updated,...additions.filter((row:any)=>!keys.has(`${row.ledger_name.toLowerCase()}|${row.box}|${row.field}|${row.voucher_id||""}`))];
            setRules(nextRules);
            prepareIfReviewed(analysis,nextRules);
          }
        }}>
          <option value="">Select emirate</option>{["Abu Dhabi","Dubai","Sharjah","Ajman","Umm Al Quwain","Ras Al Khaimah","Fujairah"].map(name=><option key={name}>{name}</option>)}
        </select></label>}
        {analysis.unresolved.length>0&&<details><summary>Items requiring classification ({analysis.unresolved.length})</summary>
          {analysis.unresolved.map((row:any)=><div key={row.ledger_name} style={{display:"flex",gap:8,alignItems:"center",flexWrap:"wrap",padding:"8px 0"}}>
            <span>{row.ledger_name} — {row.entries} entries ({row.voucher_types.join(", ")})</span>
            <select aria-label={`VAT box for ${row.ledger_name}`} value={manualBoxes[row.ledger_name]??""} onChange={e=>setManualBoxes(current=>({...current,[row.ledger_name]:e.target.value}))}>
              <option value="">Select box</option>{[0,1,2,3,4,5,6,7,9,10].map(box=><option key={box} value={box}>{box===0?"0 — Exclude":`Box ${box}`}</option>)}
            </select>
            <select aria-label={`VAT field for ${row.ledger_name}`} value={manualFields[row.ledger_name]??"amount"} disabled={[4,5].includes(Number(manualBoxes[row.ledger_name]))} onChange={e=>setManualFields(current=>({...current,[row.ledger_name]:e.target.value as "amount"|"vat"}))}>
              <option value="amount">Amount</option><option value="vat">VAT</option>
            </select>
            <Button type="button" disabled={manualBoxes[row.ledger_name]===undefined||manualBoxes[row.ledger_name]===""||rules.some((rule:any)=>rule.ledger_name===row.ledger_name&&rule.field===(manualFields[row.ledger_name]??"amount"))} onClick={()=>{
              const box=Number(manualBoxes[row.ledger_name]);
              if(box===1&&!emirate){setError("Select the reporting emirate before using Box 1.");return;}
              const nextRules=[...rules,{ledger_name:row.ledger_name,box,field:manualFields[row.ledger_name]??"amount",...(box===1?{emirate}:{} )}];
              setRules(nextRules); setError(""); prepareIfReviewed(analysis,nextRules);
            }}>Add reviewed classification</Button>
          </div>)}
        </details>}
        {analysis.recommendations?.length>0&&<details><summary>Suggested matches to review ({analysis.recommendations.length})</summary>
          <ul>{analysis.recommendations.map((row:any)=><li key={`${row.ledger_name}-${row.field}`}>
            {row.ledger_name} → Box {" "}<select aria-label={`VAT box for ${row.ledger_name}`} value={recommendationBoxes[row.ledger_name]??row.box} onChange={e=>setRecommendationBoxes(current=>({...current,[row.ledger_name]:Number(e.target.value)}))}>
              {(row.field==="vat"?[1,2,3,6,7,9,10]:[0,1,2,3,4,5,6,7,9,10]).map(box=><option key={box} value={box}>{box===0?"0 — Exclude":box}</option>)}
            </select> {row.field}. {row.reason} {" "}
            <Button type="button" disabled={row.requires_source_review||rules.some((rule:any)=>rule.ledger_name===row.ledger_name&&rule.field===row.field)} onClick={()=>{
              const box=recommendationBoxes[row.ledger_name]??row.box;
              if(box===1&&!emirate){setError("Select the reporting emirate before using a Box 1 suggestion.");return;}
              const nextRules=[...rules,{ledger_name:row.ledger_name,box,field:row.field,...(box===1?{emirate}:{} )}];
              setRules(nextRules); setError(""); prepareIfReviewed(analysis,nextRules);
            }}>{row.requires_source_review?"Source-specific review required":"Use suggestion"}</Button>
          </li>)}</ul>
        </details>}
        {analysis.control_movements&&<p>VAT control movement from Tally: {analysis.control_ledgers?.input||"Input ledger not matched"} {analysis.control_movements.input_movement??"not matched"} AED; {analysis.control_ledgers?.output||"Output ledger not matched"} {analysis.control_movements.output_movement??"not matched"} AED.{analysis.control_error?` ${analysis.control_error}`:""}</p>}
        {analysis.classification_error&&<p>Some ledger group suggestions could not be loaded: {analysis.classification_error}</p>}
        <p>{analysis.note}</p>
      </div>}
      <label>Return starts <input type="date" value={from} onChange={e=>setFrom(e.target.value)}/></label>
      <label>Return ends <input type="date" value={to} onChange={e=>setTo(e.target.value)}/></label>
      <label>Input VAT control ledger <input value={input} onChange={e=>setInput(e.target.value)}/></label>
      <label>Output VAT control ledger <input value={output} onChange={e=>setOutput(e.target.value)}/></label>
      <label>Optional reviewed classification CSV (advanced) <input type="file" accept=".csv" onChange={e=>{const f=e.target.files?.[0];if(f)void act(async()=>{setRules(parseInventoryImport(await f.text()).map(r=>({...r,box:Number(r.box)})));});}}/></label>
      <p>Jaxfor Finance applies approved mappings and matches transactions when the VAT evidence is clear. It pauses for uncertain treatments; the draft prepares automatically after required reviews and the Box 1 emirate are resolved. CA approval stays separate. Use the CSV for voucher-specific exceptions or reverse-charge overrides.</p>
      {rules.length>0&&<details><summary>Review {rules.length} ledger classifications</summary><div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table><thead><tr><th>Ledger</th><th>Box</th><th>Field</th><th>Emirate</th></tr></thead><tbody>{rules.map((r,i)=><tr key={i}><td>{r.ledger_name}</td><td>{r.box}</td><td>{r.field}</td><td>{r.emirate||"—"}</td></tr>)}</tbody></table></div></details>}
      <label>CA preparation note <textarea value={note} onChange={e=>setNote(e.target.value)}/></label>
      <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" onClick={()=>void act(async()=>setData(await api.patch(root+"/vat",{configuration:{return_start:from,return_end:to,input_ledger:input,output_ledger:output,mappings:apiMappings(rules),review_note:note}})))}>Prepare draft from Tally and reconcile totals</Button>
      <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={!data?.evidence?.fingerprint||data?.status!=="DRAFT"} onClick={()=>void act(async()=>setData(await api.patch(root+"/vat/approve",{})))}>Approve reviewed VAT workpaper</Button>
    </fieldset>
    {data?.boxes&&<div className="table-scroll" tabIndex={0} role="region" aria-label="Scrollable data table"><table style={{width:"100%",marginTop:12}}><thead><tr><th>VAT box</th><th>Amount AED</th><th>VAT AED</th></tr></thead><tbody>{[1,2,3,4,5,6,7,9,10,11,12].map(n=><tr key={n}><td>Box {n}{n===11?" — total inputs":n===12?" — total due tax":""}</td><td>{data.boxes[`box${n}`]?.amount?.toFixed(2)}</td><td>{data.boxes[`box${n}`]?.vat?.toFixed(2)}</td></tr>)}</tbody></table></div>}
    {data?.emirates && Object.keys(data.emirates).length>0 && <details><summary>Standard-rated supplies by reporting emirate</summary>{Object.entries(data.emirates).map(([key,value])=><p key={key}>{key.replaceAll("_"," ")}: {String(value)}</p>)}</details>}
    {data?.boxes&&<p>Total output VAT: {data.boxes.box8_total_output_vat?.toFixed(2)} · Recoverable VAT: {data.boxes.box13_total_input_vat?.toFixed(2)} · Net VAT: {data.boxes.box14_net_vat_due?.toFixed(2)}</p>}
    {data?.status==="APPROVED"&&<fieldset disabled={busy}>
      <label>EmaraTax submission reference <input value={ack} onChange={e=>setAck(e.target.value)}/></label>
      <label>Filing acknowledgement <input type="file" onChange={e=>{const f=e.target.files?.[0];if(f)void act(async()=>setAckDoc((await uploadDocument(f,clientId)).id));}}/></label>
      <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" type="button" disabled={!ack.trim()||!ackDoc} onClick={()=>void act(async()=>{await api.post(root+"/ack",{emaratax_ref:ack,ack_document_id:ackDoc});setData(await api.get(root+"/vat"));})}>Record verified filing evidence</Button>
    </fieldset>}
  </section>;
}
