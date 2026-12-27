"use client"
import {useEffect,useState} from "react"
import {api} from "@/lib/api"
import {Answer,blank,columns,Doc,fields,Group,human,message,root,Run,Table} from "./contracts"

export function Original({run,doc}:{run:Run,doc:Doc}){
 const [url,setUrl]=useState(""),[error,setError]=useState(""),[retry,setRetry]=useState(0)
 useEffect(()=>{
  const ctrl=new AbortController()
  api.get<{url:string}>(root+"/"+run.id+"/preview/"+doc.id,ctrl.signal).then(v=>{
   if(!ctrl.signal.aborted)setUrl(v.url)
  }).catch(e=>{if(!ctrl.signal.aborted)setError(message(e))})
  return ()=>ctrl.abort()
 },[doc.id,run.id,retry])
 return <div className="va-original"><div className="va-row"><strong>{doc.name}</strong>
 {url&&<a href={url} target="_blank" rel="noreferrer">Open original ↗</a>}
 <button onClick={()=>{setUrl("");setError("");setRetry(retry+1)}}>Reload</button></div>
 {error?<p role="alert">{error}</p>:!url?<p>Loading original…</p>:doc.layout==="pdf"?
 <iframe title="Original PDF" referrerPolicy="no-referrer" src={url}/>:
 ["png","jpg","jpeg","webp"].includes(doc.layout)?<img alt={doc.name} referrerPolicy="no-referrer" src={url}/>:<p>Open the original to review this format.</p>}</div>
}

const kinds=["purchase_invoice","sales_invoice","credit_note","debit_note","receipt","payment_voucher","journal_voucher","contra_voucher","petty_cash","purchase_order","receipt_note","delivery_note","customer_return_note","supplier_return_note","bank_statement","bank_charges_voucher","other"]
const relations=["order_grn","order_invoice","receipt_note_invoice","delivery_note_invoice","settlement_invoice","credit_invoice","refund_credit","customer_return_note_invoice","supplier_return_note_invoice","return_credit","bank_transaction"]

export function Answers({run,canEdit,busy,save,dirty,edit}:{dirty:boolean,edit:(value:boolean)=>void,run:Run,canEdit:boolean,busy:boolean,save:(a:Record<string,Answer>)=>Promise<boolean>}){
 const docs=run.groups.flatMap(g=>g.documents.map(d=>({...d,group:g})))
 const [idx,select]=useState(Math.max(0,docs.findIndex(d=>!run.answers[d.id])))
 const doc=docs[idx]
 const [entry,set]=useState<Answer>(run.answers[doc.id]??blank())
 const [error,fail]=useState("")
 const [preview,show]=useState(false)
 function choose(i:number){
  if(dirty&&!window.confirm("Discard unsaved answers for this document?"))return
  edit(false);fail("");select(i);set(run.answers[docs[i].id]??blank())
 }
 function change(fn:(v:Answer)=>void){const v=structuredClone(entry);fn(v);set(v);edit(true)}
 async function imported(file:File){
  try{
   fail("")
   if(file.size>6000000)throw Error("Use an answer file smaller than 6 MB.")
   const data=JSON.parse(await file.text())
   if(data.version!==1||!Array.isArray(data.documents)||!data.documents.length)throw Error("Use the answer sheet format downloaded here.")
   const answers:Record<string,Answer>={}
   for(const item of data.documents){
    const matches=docs.filter(d=>d.hash===item.sha256&&(!item.company||item.company===d.group.id))
    if(matches.length!==1||answers[matches[0].id])throw Error("Each answer must match one unique selected file. Check hashes and company.")
    answers[matches[0].id]=item.expected
   }
   if(!window.confirm("Replace the draft answers for "+data.documents.length+" matching originals? Check each answer before submitting."))return
   if(await save(answers)){set(answers[doc.id]??entry);edit(false)}
  }catch(e){fail(message(e))}
 }
 const extraction=run.mode==="provider"||run.mode==="first_pass"
 return <>
 <div className="va-row"><strong>{Object.keys(run.answers).length} of {docs.length} answers saved</strong>
 <button onClick={()=>{show(!preview)}}>{preview?"Hide original":"Show original"}</button>
 {canEdit&&<><button onClick={()=>import("./contracts").then(({download})=>download("answer-sheet.json",{version:1,documents:docs.map(d=>({company:d.group.id,sha256:d.hash,file:d.name,expected:run.answers[d.id]??blank()}))}))}>Download sheet</button>
 <label className="va-import">Import answers<input type="file" accept=".json" disabled={dirty||busy} onChange={e=>{const file=e.target.files?.[0];if(file)void imported(file);e.target.value=""}}/></label></>}</div>
 <p>Use the original and independent records. Blank fields mean the value should be absent. Predictions stay hidden here until the run finishes.</p>
 {error&&<p role="alert">{error}</p>}
 <div className="va-row"><button disabled={idx===0||busy} onClick={()=>choose(idx-1)}>Previous</button>
 <select aria-label="Select document" disabled={busy} value={idx} onChange={e=>choose(+e.target.value)}>{docs.map((d,i)=><option key={d.id} value={i}>{run.answers[d.id]?"✓ ":""}{i+1}. {d.group.name} / {d.name}</option>)}</select>
 <button disabled={idx===docs.length-1||busy} onClick={()=>choose(idx+1)}>Next</button></div>
 <div className={preview?"va-split":""}>{preview&&<Original key={doc.id} run={run} doc={doc}/>}
 <div><fieldset disabled={!canEdit||busy}>
 <datalist id="va-types">{kinds.map(x=><option key={x}>{x}</option>)}</datalist>
 <datalist id="va-links">{relations.map(x=><option key={x}>{x}</option>)}</datalist>
 <div className="va-grid">{fields.map(k=><label key={k}>{human(k)}{k==="document_type"?" *":""}<input list={k==="document_type"?"va-types":undefined} type={k==="document_date"?"date":"text"} value={entry.fields[k]??""} onChange={e=>change(a=>{a.fields[k]=e.target.value||null})}/></label>)}</div>
 {(Object.keys(columns) as Table[]).map(t=><details key={t}><summary>{human(t)} ({entry.rows[t].length})</summary>
 {entry.rows[t].map((row,i)=><div key={i} className="va-grid">{columns[t].map(k=><label key={k}>{human(k)}<input value={row[k]??""} onChange={e=>change(a=>{a.rows[t][i][k]=e.target.value||null})}/></label>)}
 <button onClick={()=>change(a=>a.rows[t].splice(i,1))}>Remove row</button></div>)}
 <button onClick={()=>change(a=>a.rows[t].push(Object.fromEntries(columns[t].map(k=>[k,null]))))}>Add row</button></details>)}
 {!extraction&&<Accounting entry={entry} group={doc.group} id={doc.id} change={change}/>}
 </fieldset>
 {canEdit&&<button className="va-primary" disabled={busy||!entry.fields.document_type} onClick={async()=>{
  if(await save({[doc.id]:entry})){edit(false);if(idx<docs.length-1){select(idx+1);set(run.answers[docs[idx+1].id]??blank())}}
 }}>{idx===docs.length-1?"Save answer":"Save & continue"}</button>}
 {dirty&&<small> Unsaved answer</small>}</div></div></>
}

function Accounting({entry,group,id,change}:{entry:Answer,group:Group,id:string,change:(fn:(a:Answer)=>void)=>void}){
 return <>
 <details><summary>Document relationships ({entry.links.length})</summary>
 {entry.links.map((edge,i)=><div key={i} className="va-grid">
 <label>Relationship<input list="va-links" value={edge.kind} onChange={e=>change(a=>{a.links[i].kind=e.target.value})}/></label>
 <label>Related original<select value={edge.target} onChange={e=>change(a=>{a.links[i].target=e.target.value})}><option value="">Choose file</option>{group.documents.filter(d=>d.id!==id).map(d=><option key={d.id} value={d.hash}>{d.name}</option>)}</select></label>
 <label>Source row, if applicable<input placeholder="transactions.0" value={edge.locator} onChange={e=>change(a=>{a.links[i].locator=e.target.value})}/></label>
 <button onClick={()=>change(a=>a.links.splice(i,1))}>Remove link</button></div>)}
 <button onClick={()=>change(a=>a.links.push({kind:"",target:"",locator:""}))}>Add link</button></details>
 <details><summary>Journal entries ({entry.vouchers.length} vouchers)</summary>
 {entry.vouchers.map((v,i)=><div key={i} className="va-journal"><div className="va-grid">
 {(["kind","date","currency"] as const).map(k=><label key={k}>{human(k)}<input type={k==="date"?"date":"text"} value={v[k]} onChange={e=>change(a=>{a.vouchers[i][k]=e.target.value})}/></label>)}</div>
 {v.entries.map((line,j)=><div key={j} className="va-grid">
 <label>Ledger<input value={line.ledger} onChange={e=>change(a=>{a.vouchers[i].entries[j].ledger=e.target.value})}/></label>
 <label>Side<select value={line.side} onChange={e=>change(a=>{a.vouchers[i].entries[j].side=e.target.value})}><option value="debit">Debit</option><option value="credit">Credit</option></select></label>
 <label>Amount<input inputMode="decimal" value={line.amount} onChange={e=>change(a=>{a.vouchers[i].entries[j].amount=e.target.value})}/></label>
 <button onClick={()=>change(a=>a.vouchers[i].entries.splice(j,1))}>Remove line</button></div>)}
 <button onClick={()=>change(a=>a.vouchers[i].entries.push({ledger:"",side:"credit",amount:""}))}>Add line</button>
 <button onClick={()=>change(a=>a.vouchers.splice(i,1))}>Remove voucher</button></div>)}
 <button onClick={()=>change(a=>a.vouchers.push({kind:"",currency:String(a.fields.currency??""),date:String(a.fields.document_date??""),entries:["debit","credit"].map(side=>({ledger:"",side,amount:""}))}))}>Add voucher</button></details>
 <details><summary>Expected exceptions ({entry.issues.length})</summary>
 {entry.issues.map((x,i)=><div className="va-row" key={i}><label>Issue code<input value={x} onChange={e=>change(a=>{a.issues[i]=e.target.value})}/></label><button onClick={()=>change(a=>a.issues.splice(i,1))}>Remove</button></div>)}
 <button onClick={()=>change(a=>a.issues.push(""))}>Add issue code</button></details>
 </>
}
