"use client";
import { useEffect, useState, useRef } from "react";
import Link from "next/link";
import { Topbar } from "@/components/layout/topbar";
import { api, getClients, uploadDocument, type Client } from "@/lib/api";
import { getAuthUser } from "@/lib/auth";
import styles from './review.module.css';

type Entry = {ledger_name:string;is_debit:boolean;amount:number;bill_ref?:string};
type Item = {document_id:string;file_name:string;document_type:string;state:string;fingerprint:string|null;reviewed?:boolean;source_fingerprint:string;confidence:number|null;
  prepared_at:string|null;filing_month:string;issues:{message:string}[];latest_job?:{message?:string;state:string;attempts:number};
  voucher:null|{id:string;type:string;status:string;party:string;date:string;amount:string;vat:string;currency:string;
    reference:string;original_invoice?:string;narration:string;entries:Entry[];stock_items:Record<string,unknown>[];
    delivery_notes:Record<string,unknown>[];receipt_notes:Record<string,unknown>[];verification?:{verified:boolean}}};
type Queue = {items:Item[];total:number;company:string;has_unprepared?:boolean;counts?:Record<string,number>};
const labels:Record<string,string>={ready_for_review:"Ready for review",needs_attention:"Needs attention",
  waiting_for_documents:"Waiting for supporting documents",preparing:"Preparing",posting:"Posting",posted:"Posted and verified",
  supporting_document:"Supporting documents",unprepared:"Not prepared"};
const button:React.CSSProperties={padding:"9px 14px",border:"1px solid #d1d5db",borderRadius:7,background:"white",cursor:"pointer"};
const primary:React.CSSProperties={...button,background:"#515cf2",color:"white",borderColor:"#515cf2"};

export default function AccountingReviewPage(){
  const [clients,setClients]=useState<Client[]>([]),[client,setClient]=useState("");
  const [queue,setQueue]=useState<Queue>({items:[],total:0,company:""}),[offset,setOffset]=useState(0);
  const [filter,setFilter]=useState("all"),[active,setActive]=useState<string|null>(null);
  const [selected,setSelected]=useState<Record<string,string>>({}),[attested,setAttested]=useState(false);
  const [busy,setBusy]=useState(false),[message,setMessage]=useState(""),[error,setError]=useState("");
  const [preview,setPreview]=useState<string|null>(null),[previewType,setPreviewType]=useState("");
  const [loading,setLoading]=useState(false);
  const input=useRef<HTMLInputElement>(null),generation=useRef(0);
  const detailPanel=useRef<HTMLElement|null>(null);
  const initialPreparation=useRef(new Set<string>());
  const [canApprove,setCanApprove]=useState(false);
  const [collapsedMonths,setCollapsedMonths]=useState<Record<string,boolean>>({});
  useEffect(()=>{getClients().then(rows=>{
    setClients(rows);
    const requested=new URLSearchParams(window.location.search).get("client_id");
    if(requested&&rows.some(row=>row.id===requested))setClient(requested);
  }).catch(e=>setError(String(e)));setCanApprove(["ca_admin","super_admin"].includes(getAuthUser()?.role||""));},[]);
  useEffect(()=>{
    setSelected({});setAttested(false);setActive(null);setPreview(null);
    setQueue({items:[],total:0,company:''});setLoading(!!client);
    if(!client){setQueue({items:[],total:0,company:""});return;}
    let cancelled=false;
    const poll=async()=>{try{
      const value=await api.get<Queue>(`/api/v1/accounting-review/${client}?offset=${offset}&limit=50&state=${filter}`);
      if(cancelled)return;
      setQueue(value);
      setLoading(false);
      if(value.has_unprepared&&!initialPreparation.current.has(client)){
        initialPreparation.current.add(client);
        void api.post(`/api/v1/accounting-review/${client}/prepare`,{}).catch(e=>{if(!cancelled)setError(e instanceof Error?e.message:"Could not prepare existing documents");});
      }
      setSelected(current=>Object.fromEntries(Object.entries(current).filter(([id,fp])=>value.items.some(i=>i.document_id===id&&i.state==="ready_for_review"&&i.fingerprint===fp))));
    }catch(e){if(!cancelled){setLoading(false);setError(e instanceof Error?e.message:"Could not load the queue");}}};
    void poll();const timer=setInterval(poll,5000);return()=>{cancelled=true;clearInterval(timer);};
  },[client,offset,filter]);
  const item=queue.items.find(i=>i.document_id===active);
  useEffect(()=>{
    if(active){
      detailPanel.current?.scrollIntoView({behavior:"smooth",block:"start"});
    }
  },[active]);
  useEffect(()=>{
    let cancelled=false;setPreview(null);
    if(active)void api.get<{url:string}>(`/api/v1/documents/${active}/file-url`).then(result=>{
      if(!cancelled){setPreview(result.url);setPreviewType(queue.items.find(i=>i.document_id===active)?.file_name.split('.').pop()?.toLowerCase()||"");}
    }).catch(()=>{if(!cancelled)setError("The source preview could not load. Open the source document to review it.");});
    return()=>{cancelled=true;};
  },[active,client]); // A signed URL is refreshed when the selected source changes.

  async function refresh(){if(client)setQueue(await api.get<Queue>(`/api/v1/accounting-review/${client}?offset=${offset}&limit=50&state=${filter}`));}
  async function prepare(){setBusy(true);setError("");try{
    await api.post(`/api/v1/accounting-review/${client}/prepare`,{});setMessage("Preparation requested. The queue updates automatically.");await refresh();
  }catch(e){setError(e instanceof Error?e.message:"Preparation failed");}finally{setBusy(false);}}
  async function upload(files:FileList|null){
    if(!client||!files?.length)return;
    const current=++generation.current,company=client;setBusy(true);setError("");
    const results:string[]=[];
    for(const [index,file] of Array.from(files).entries()){
      setMessage(`Uploading ${index+1} of ${files.length}: ${file.name}`);
      try{await uploadDocument(file,company);}catch(e){results.push(`${file.name}: ${e instanceof Error?e.message:"Upload failed"}`);}
    }
    if(current===generation.current){setMessage("Uploads finished. Documents are being extracted and prepared automatically.");setError(results.join("\n"));setBusy(false);await refresh();}
    if(input.current)input.current.value="";
  }
  async function approve(){if(!attested)return;setBusy(true);setError("");try{
    const result=await api.post<{results:{status:string;message?:string}[]}>(`/api/v1/accounting-review/${client}/approve`,{
      reviewed:true,items:Object.entries(selected).map(([document_id,fingerprint])=>({document_id,fingerprint}))});
    const blocked=result.results.filter(r=>r.status==="needs_attention");
    setMessage(`${result.results.length-blocked.length} approved and queued. ${blocked.length} need attention.`);
    if(blocked.length)setError(blocked.map(r=>r.message).join("\n"));
    setSelected({});setAttested(false);await refresh();
  }catch(e){setError(e instanceof Error?e.message:"Approval failed");}finally{setBusy(false);}}
  async function recover(id:string){setBusy(true);setError("");try{
    await api.post(`/api/v1/accounting-review/${client}/recover/${id}`,{});setMessage("Recovery queued. The existing posting will be checked before any write.");await refresh();
  }catch(e){setError(e instanceof Error?e.message:"Recovery failed");}finally{setBusy(false);}}
  async function confirmFields(row:Item){setBusy(true);setError("");try{
    await api.post(`/api/v1/accounting-review/${client}/source-review/${row.document_id}`,{reviewed:true,fingerprint:row.source_fingerprint});
    setMessage("Source field review recorded. Readiness checks are running again.");await refresh();
  }catch(e){setError(e instanceof Error?e.message:"Could not record field review");}finally{setBusy(false);}}
  async function markReviewed(row:Item){if(!row.fingerprint)return;setBusy(true);setError("");try{
    await api.post(`/api/v1/accounting-review/${client}/mark-reviewed/${row.document_id}`,{document_id:row.document_id,fingerprint:row.fingerprint});
    setMessage("Review saved. This draft remains unapproved and unposted.");await refresh();
  }catch(e){setError(e instanceof Error?e.message:"Could not save review");}finally{setBusy(false);}}
  async function withdraw(id:string){setBusy(true);setError("");try{
    await api.post(`/api/v1/accounting-review/${client}/withdraw/${id}`,{});
    setMessage("Approval withdrawn. Correct the draft or source fields, then refresh checks before approving again.");await refresh();
  }catch(e){setError(e instanceof Error?e.message:"Could not withdraw approval");}finally{setBusy(false);}}
  async function rebuild(id:string){setBusy(true);setError("");try{
    await api.post(`/api/v1/accounting-review/${client}/rebuild/${id}`,{});
    setMessage("Preparing a fresh draft from the source. The previous draft is retained for audit.");await refresh();
  }catch(e){setError(e instanceof Error?e.message:"Could not rebuild the draft");}finally{setBusy(false);}}
  const visible=queue.items;
  const monthGroups=Object.entries(visible.reduce<Record<string,Item[]>>((groups,row)=>{
    const month=row.state==="supporting_document"&&(!row.filing_month||row.filing_month==="undated")
      ?"supporting-evidence":row.filing_month||row.voucher?.date?.slice(0,7)||"undated";
    (groups[month]??=[]).push(row);return groups;
  },{})).sort(([a],[b])=>b.localeCompare(a));
  function monthLabel(month:string){if(month==="undated")return "Date to confirm";if(month==="supporting-evidence")return "Supporting evidence";const date=new Date(`${month}-01T12:00:00`);return Number.isNaN(date.valueOf())?month:date.toLocaleDateString(undefined,{month:"long",year:"numeric"});}
  return <div style={{background:"#f8fafc",minHeight:"100vh"}}><Topbar title="Accounting review" subtitle="Upload, review and track company documents"/>
    <main style={{padding:"24px clamp(12px,3vw,32px)",maxWidth:1800,margin:"auto"}}>
      <div style={{display:"flex",gap:12,flexWrap:"wrap",alignItems:"center",marginBottom:20}}>
        <label>Company <select aria-label="Company" value={client} disabled={busy} style={button} onChange={e=>{setClient(e.target.value);setOffset(0);setError("");setMessage("");}}><option value="">Select a company</option>{clients.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
        <input ref={input} type="file" multiple hidden accept=".pdf,.jpg,.jpeg,.png,.webp" onChange={e=>void upload(e.target.files)}/>
        <button style={primary} disabled={!client||busy} onClick={()=>input.current?.click()}>Upload a batch</button>
        <button style={button} disabled={!client||busy} onClick={()=>void prepare()}>Prepare / refresh checks</button>
      </div>
      <p style={{color:"#475569"}}>Upload invoices and supporting notes together or in any order. Clearbook prepares drafts; only reviewed, authorised approvals are queued for posting.</p>
      <p style={{color:"#64748b",fontSize:13}}>PDF, JPEG, PNG or WebP · up to 25 MB per file. Unreadable scans remain in Needs attention.</p>
      {message&&<p role="status" style={{padding:12,background:"#ecfdf5",borderRadius:8}}>{message}</p>}
      {error&&<p role="alert" style={{padding:12,background:"#fef2f2",color:"#991b1b",whiteSpace:"pre-wrap",borderRadius:8}}>{error}</p>}
      {client&&<><div role="tablist" aria-label="Review queue categories" style={{display:"flex",gap:8,flexWrap:"wrap",margin:"20px 0"}}>
        {["all","ready_for_review","needs_attention","waiting_for_documents","preparing","posting","posted","supporting_document"].map(state=><button key={state} role="tab" aria-selected={filter===state} style={filter===state?primary:button} onClick={()=>{setFilter(state);setOffset(0);}}>{labels[state]||"All"} ({queue.counts?.[state]||0})</button>)}
      </div><p style={{fontSize:13,color:"#64748b"}}>Showing documents {queue.total?offset+1:0}–{Math.min(offset+50,queue.total)} of {queue.total} in this category.</p>
      <div className={styles.workspace}>
        <section aria-label="Document queue" style={{background:"white",padding:16,borderRadius:10,border:"1px solid #e2e8f0"}}>
          {loading?<p role="status">Loading company documents…</p>:visible.length===0&&<p>No documents in this category.</p>}
          {monthGroups.map(([month,rows])=><section key={month} className={styles.monthGroup} aria-label={`${monthLabel(month)} filing`}>
            <button type="button" className={styles.monthHeader} aria-expanded={!collapsedMonths[month]} onClick={()=>setCollapsedMonths(old=>({...old,[month]:!old[month]}))}>
              <span className={styles.monthChevron} aria-hidden="true">{collapsedMonths[month]?"›":"⌄"}</span>
              <span className={styles.monthTitle}>{monthLabel(month)}<small>{rows.length} {rows.length===1?"document":"documents"}</small></span>
              <span className={styles.monthStates}>{Object.entries(rows.reduce<Record<string,number>>((counts,row)=>({...counts,[row.state]:(counts[row.state]||0)+1}),{})).map(([state,count])=><span key={state}>{labels[state]||state} · {count}</span>)}</span>
            </button>
            {!collapsedMonths[month]&&<div className={styles.documentGrid}>{rows.map(row=><article key={row.document_id} className={`${styles.documentCard} ${active===row.document_id?styles.documentCardActive:""}`}>
            <div style={{display:"flex",gap:10,alignItems:"start"}}>
              {canApprove&&row.voucher&&<input aria-label={`Select reviewed ${row.file_name}`} type="checkbox" disabled={row.state!=="ready_for_review"||busy} checked={!!selected[row.document_id]} onChange={e=>{setSelected(old=>{const next={...old};if(e.target.checked&&row.fingerprint)next[row.document_id]=row.fingerprint;else delete next[row.document_id];return next;});setAttested(false);}}/>}
              <button className={styles.documentSelect} aria-pressed={active===row.document_id} onClick={()=>{setActive(row.document_id);setError("");}}><strong>{row.file_name}</strong><div className={styles.documentParty}>{row.voucher?.party||row.document_type||"Processing"}</div><div className={styles.documentMeta}>{row.voucher?`${row.voucher.currency||"AED"} ${Number(row.voucher.amount).toLocaleString(undefined,{minimumFractionDigits:2})} · `:""}{labels[row.state]||row.state}</div></button>
            </div>
            {row.voucher&&!['posted','posting'].includes(row.state)&&<span aria-label={row.reviewed?"Proposal reviewed":"Proposal not reviewed"} style={{display:"inline-block",margin:"8px 0 0 24px",padding:"3px 8px",borderRadius:999,fontSize:12,fontWeight:600,color:row.reviewed?"#166534":"#92400e",background:row.reviewed?"#dcfce7":"#fef3c7"}}>{row.reviewed?"Reviewed · waiting for batch approval":"Not reviewed"}</span>}
            {!row.voucher&&row.state==="supporting_document"&&<span style={{display:"inline-block",margin:"8px 0 0 0",padding:"3px 8px",borderRadius:999,fontSize:12,color:"#475569",background:"#f1f5f9"}}>Evidence only · no voucher to review</span>}
            {row.issues.map((issue,i)=><p key={i} style={{color:"#92400e",fontSize:13,margin:"8px 0 0 24px"}}>{issue.message}</p>)}
            {row.latest_job?.message&&!row.issues.some(issue=>issue.message===row.latest_job?.message)&&<p style={{fontSize:13,color:"#64748b"}}>{row.latest_job.message}</p>}
          </article>)}</div>}
          </section>)}
          <div style={{display:"flex",gap:8,marginTop:16}}><button style={button} disabled={offset===0||busy} onClick={()=>setOffset(Math.max(0,offset-50))}>Previous</button><button style={button} disabled={offset+50>=queue.total||busy} onClick={()=>setOffset(offset+50)}>Next</button></div>
          {canApprove&&<div style={{marginTop:20,borderTop:"1px solid #e2e8f0",paddingTop:16}}><label><input type="checkbox" checked={attested} disabled={!Object.keys(selected).length||busy} onChange={e=>setAttested(e.target.checked)}/> I reviewed the source documents and proposed accounting for the selected entries.</label><p><button style={primary} disabled={!attested||!Object.keys(selected).length||busy} onClick={()=>void approve()}>Approve & queue {Object.keys(selected).length} reviewed entries</button></p><small>Posting runs in the background. Changed proposals require a fresh review.</small></div>}
        </section>
        <section ref={detailPanel} id="source-and-proposed-entry" aria-label="Source and proposed entry" aria-live="polite" style={{background:"white",padding:16,borderRadius:10,border:"1px solid #e2e8f0",minWidth:0}}>
          {!item?<p>Select a document to compare its source and proposed entry.</p>:<><h2 style={{fontSize:18}}>{item.file_name}</h2>
            <div style={{display:"flex",gap:12,marginBottom:14}}><Link href={`/documents/${item.document_id}`}>Review / correct source fields</Link>{item.voucher&&<Link href={`/vouchers/${item.voucher.id}`}>Review full voucher</Link>}</div>
            {item.voucher&&!['posted','posting'].includes(item.state)&&<p role="status" style={{padding:10,borderRadius:8,color:item.reviewed?"#166534":"#92400e",background:item.reviewed?"#dcfce7":"#fef3c7"}}>{item.reviewed?"Reviewed and saved for the later batch approval.":"Not yet marked reviewed. Marking it reviewed keeps the voucher in Draft; it does not approve or post it."}{item.state==="ready_for_review"&&<span> <button style={button} disabled={busy||!!item.reviewed||!item.fingerprint} onClick={()=>void markReviewed(item)}>{item.reviewed?"Review saved":"Mark proposal reviewed"}</button></span>}</p>}
            <div className={styles.comparison}><div>
            {preview&&(previewType==="pdf"?<iframe title="Source document preview" src={preview} style={{width:"100%",height:420,border:"1px solid #e2e8f0"}}/>:["png","jpg","jpeg","webp"].includes(previewType)?<img alt="Source document" src={preview} style={{maxWidth:"100%",maxHeight:500,objectFit:"contain"}}/>:<a href={preview} target="_blank" rel="noreferrer">Open source file</a>)}
            {item.state==='needs_attention'&&item.issues.some(i=>i.message.startsWith('The extracted document needs a field review'))&&<p><button style={button} disabled={busy||!preview} onClick={()=>void confirmFields(item)}>I checked the source fields, company and counterparty</button></p>}
            </div><div>
            {item.voucher&&<><h3>{item.voucher.type} · {item.voucher.date}</h3><p>{item.voucher.party} · {item.voucher.reference}</p>{item.voucher.original_invoice&&<p>Original invoice: {item.voucher.original_invoice}</p>}
              <div style={{overflowX:"auto"}}><table style={{width:"100%",borderCollapse:"collapse"}}><thead><tr><th style={{textAlign:"left"}}>Ledger</th><th>Debit</th><th>Credit</th><th>Bill</th></tr></thead><tbody>{item.voucher.entries.map((entry,i)=><tr key={i}><td style={{padding:"8px 0"}}>{entry.ledger_name}</td><td style={{textAlign:"right"}}>{entry.is_debit?Number(entry.amount).toFixed(2):"—"}</td><td style={{textAlign:"right"}}>{!entry.is_debit?Number(entry.amount).toFixed(2):"—"}</td><td>{entry.bill_ref||"—"}</td></tr>)}</tbody></table></div>
              <p>VAT: {item.voucher.vat} · Total: {item.voucher.amount} {item.voucher.currency}</p><p>{item.voucher.narration}</p>
              {!!item.voucher.stock_items.length&&<><h4>Stock</h4>{item.voucher.stock_items.map((stock,i)=><p key={i}>{String(stock.name)} · {String(stock.quantity)} {String(stock.per)} · {String(stock.godown||"")} {String(stock.batch||"")}</p>)}</>}
              {[...item.voucher.delivery_notes,...item.voucher.receipt_notes].map((note,i)=><p key={i}>Supporting movement: {String(note.delivery_note_no||note.receipt_note_no)} · {String(note.date)}</p>)}
              {canApprove&&item.state!=='posted'&&["verification_failed","approved","queued_for_tally","posting_to_tally","synced_to_tally","posted_to_tally"].includes(item.voucher.status)&&<button style={button} disabled={busy} onClick={()=>void recover(item.voucher!.id)}>Verify / resume existing posting</button>}
              {canApprove&&["approved","queued_for_tally"].includes(item.voucher.status)&&<p><button style={button} disabled={busy} onClick={()=>void withdraw(item.voucher!.id)}>Withdraw approval for correction</button></p>}
              {item.state==='needs_attention'&&['draft','pending_approval'].includes(item.voucher.status)&&<p><button style={button} disabled={busy} onClick={()=>void rebuild(item.document_id)}>Prepare fresh draft from source</button></p>}
            </>}
            </div></div>
          </>}
        </section>
      </div></>}
    </main></div>;
}
