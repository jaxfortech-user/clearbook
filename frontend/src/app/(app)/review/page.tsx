"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { useEffect, useState, useRef } from "react";
import Link from "next/link";
import { CompanyTallySetup } from "@/components/company-tally-setup";
import { workspacePath, type TallyWorkspace } from "@/components/tally-workspaces";

const trackingWarning = "Enable delivery/receipt tracking in this Tally company";
function otherIssues(message: string) {
  return message.split("; ").filter(text => text !== trackingWarning).join("; ");
}
import { ChevronDown, ChevronRight, FileText, List } from "lucide-react";
import { Topbar } from "@/components/layout/topbar";
import { api, getClients, uploadDocument, type Client } from "@/lib/api";
import { getAuthUser } from "@/lib/auth";
import styles from './review.module.css';

type Entry = {ledger_name:string;is_debit:boolean;amount:number;bill_ref?:string};
type Item = {document_id:string;file_name:string;document_type:string;state:string;fingerprint:string|null;reviewed?:boolean;source_fingerprint:string;source_checks?:string[];confidence:number|null;
  prepared_at:string|null;filing_month:string;issues:{message:string;purchase_documents?:string[]}[];latest_job?:{message?:string;state:string;attempts:number};
  voucher:null|{id:string;type:string;status:string;party:string;date:string;amount:string;vat:string;currency:string;
    accounting_context?:{source_currency?:string;source_total?:string;aed_per_unit?:string;terms?:{rate_evidence?:string;tax_treatment?:string;retention_amount?:string;advance_reference?:string;transaction_kind?:string}};reference:string;original_invoice?:string;narration:string;entries:Entry[];stock_items:Record<string,unknown>[];
    delivery_notes:Record<string,unknown>[];receipt_notes:Record<string,unknown>[];verification?:{verified:boolean}}};
type Queue = {items:Item[];total:number;company:string;has_unprepared?:boolean;counts?:Record<string,number>};
const reviewable=(row:Item)=>!!row.fingerprint&&["ready_for_review","awaiting_purchase"].includes(row.state);
const labels:Record<string,string>={ready_for_review:"Ready for review",awaiting_purchase:"Awaiting purchase posting",needs_attention:"Needs attention",
  waiting_for_documents:"Waiting for supporting documents",preparing:"Preparing",posting:"Posting",posted:"Posted and verified",
  supporting_document:"Supporting documents",unprepared:"Not prepared"};
const button:React.CSSProperties={padding:"9px 14px",border:"1px solid var(--color-border-strong)",borderRadius:10,background:"white",cursor:"pointer"};
const queueFilters=["all","ready_for_review","awaiting_purchase","needs_attention","waiting_for_documents","preparing","posting","posted","supporting_document"];
const evidenceNotice="Retained as supporting evidence; it does not post a separate financial voucher.";
const primary:React.CSSProperties={...button,background:"var(--color-accent)",color:"white",borderColor:"var(--color-accent)"};

export default function AccountingReviewPage(){
  const [clients,setClients]=useState<Client[]>([]),[client,setClient]=useState("");
  const [company,setCompany]=useState(""),[workspaces,setWorkspaces]=useState<TallyWorkspace[]>([]);
  const workspaceGeneration=useRef(0);
  const [queue,setQueue]=useState<Queue>({items:[],total:0,company:""}),[offset,setOffset]=useState(0);
  const [filter,setFilter]=useState("all"),[active,setActive]=useState<string|null>(null);
  const [selected,setSelected]=useState<Record<string,Item>>({}),[attestedKey,setAttestedKey]=useState("");
  const batch=Object.values(selected);
  const selectionKey=JSON.stringify(batch.map(row=>[row.document_id,row.fingerprint]));
  const attested=batch.length>0 && attestedKey===selectionKey;
  function setAttested(checked:boolean){setAttestedKey(checked?selectionKey:"");}
  const missingReceipts=new Set(batch.flatMap(row=>row.issues.flatMap(i=>i.purchase_documents||[])).filter(id=>!selected[id]));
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
    const requested=chosenCompany(rows);
    if(requested&&rows.some(row=>row.id===requested))setCompany(requested);
  }).catch(e=>setError(String(e)));setCanApprove(["ca_admin","super_admin"].includes(getAuthUser()?.role||""));},[]);
  useEffect(()=>{
    let cancelled=false;
    ++workspaceGeneration.current;
    setClient("");setWorkspaces([]);setSelected({});setAttested(false);setMasterClient("");
    if(company) void api.get<TallyWorkspace[]>(workspacePath(company)).then(rows=>{
      if(cancelled)return;
      setWorkspaces(rows);
      if(rows.length===1)setClient(rows[0].id);
    }).catch(e=>{if(!cancelled)setError(e.message);});
    return()=>{cancelled=true;};
  },[company]);
  async function openWorkspace(id:string){
    const generation=++workspaceGeneration.current;
    setClient("");setSelected({});setAttested(false);setMasterClient("");setOffset(0);setError("");setMessage("");
    if(!id)return;
    try{
      const result=await api.post<{id:string;sync:null|{added:number;updated:number;blocked:string[]}}>(
        `${workspacePath(company)}/${id}/open`,{});
      if(generation!==workspaceGeneration.current)return;
      initialPreparation.current.delete(result.id);
      setClient(result.id);
      if(result.sync?.blocked.length)setMessage("Some shared sources changed after posting. Their earlier history is retained and needs review.");
    }catch(e){if(generation===workspaceGeneration.current)setError(e instanceof Error?e.message:"Could not open Tally workspace");}
  }
  useEffect(()=>{
    setAttested(false);setActive(null);setPreview(null);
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
      setSelected(current=>{
        const next={...current};
        for(const row of value.items){
          if(!current[row.document_id])continue;
          if(!reviewable(row)||current[row.document_id].fingerprint!==row.fingerprint)delete next[row.document_id];
          else next[row.document_id]=row;
        }
        return next;
      });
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
      reviewed:true,items:batch.map(({document_id,fingerprint})=>({document_id,fingerprint}))});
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
  const [masterClient, setMasterClient] = useState("");
  const visible=queue.items;
  const trackingCount=visible.filter(row => row.issues.some(i => i.message.includes(trackingWarning))
    || row.latest_job?.message?.includes(trackingWarning)).length;
  const monthGroups=Object.entries(visible.reduce<Record<string,Item[]>>((groups,row)=>{
    const month=row.state==="supporting_document"&&(!row.filing_month||row.filing_month==="undated")
      ?"supporting-evidence":row.filing_month||row.voucher?.date?.slice(0,7)||"undated";
    (groups[month]??=[]).push(row);return groups;
  },{})).sort(([a],[b])=>b.localeCompare(a));
  function monthLabel(month:string){if(month==="undated")return "Date to confirm";if(month==="supporting-evidence")return "Supporting evidence";const date=new Date(`${month}-01T12:00:00`);return Number.isNaN(date.valueOf())?month:date.toLocaleDateString(undefined,{month:"long",year:"numeric"});}
  return <div style={{background:"var(--color-background-soft)",minHeight:"100vh"}}><Topbar title="Accounting review" subtitle="Upload, review and track company documents"/>
    <main className={styles.page}>
      <div className={styles.toolbar}>
        <label className={styles.companyField}>Company <select aria-label="Company" value={company} disabled={busy} style={button} onChange={e=>{setMasterClient("");setCompany(rememberCompany(e.target.value));setOffset(0);setError("");setMessage("");}}><option value="">Select a company</option>{clients.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
        {company&&workspaces.length>1&&<label className={styles.companyField}>Posting destination <select aria-label="Posting destination" value={client} disabled={busy} style={button} onChange={e=>void openWorkspace(e.target.value)}>
          <option value="">Select a Tally PC</option>{workspaces.map(w=><option key={w.id} value={w.id}>{w.pc_name} · {w.tally_company||"Not configured"}</option>)}
        </select></label>}
        {client&&client!==company&&<button style={button} disabled={busy} onClick={()=>void openWorkspace(client)}>Refresh shared documents</button>}
        <input ref={input} type="file" multiple hidden accept=".pdf,.jpg,.jpeg,.png,.webp" onChange={e=>void upload(e.target.files)}/>
        <button style={primary} disabled={!company||busy||client!==company} onClick={()=>input.current?.click()}>Upload a batch</button>
        <button style={button} disabled={!client||busy} onClick={()=>void prepare()}>Prepare / refresh checks</button>{client && canApprove && <button style={button} disabled={busy} aria-expanded={masterClient===client}
          onClick={()=>setMasterClient(masterClient===client ? "" : client)}>{masterClient===client ? "Close master review" : "Review Tally masters"}</button>}
        <p className={styles.uploadHint}>PDF, JPEG, PNG or WebP · up to 25 MB per file. You can upload invoices and supporting notes in any order.</p>
      </div>
      {message&&<p role="status" style={{padding:12,background:"#ecfdf5",borderRadius:8}}>{message}</p>}
      {error&&<p role="alert" style={{padding:12,background:"#fef2f2",color:"#991b1b",whiteSpace:"pre-wrap",borderRadius:8}}>{error}</p>}
      {client&&<>
      {trackingCount>0 && <div role="status" className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-amber-950">
        <strong>{trackingWarning}</strong>
        <p>{trackingCount} documents on this page need tracking. Activate Receipt Note and Delivery Note in Tally, then refresh checks.</p>
        <Link className="underline" href={`/clients/${client}?tab=tally`}>Open company settings</Link>
      </div>}
      {canApprove && masterClient===client && <CompanyTallySetup key={client} clientId={client} mastersOnly />}
      <section aria-label="Document queue" className={styles.queue}>
        <header className={styles.queueHeader}><h2><List size={19} aria-hidden /> Review queue</h2></header>
        <div className={styles.queueBody}>
          <div role="tablist" aria-label="Review queue categories" className={styles.filters}>
            {queueFilters.map(state=>(
              <button key={state} role="tab" aria-selected={filter===state} className={styles.filter}
                onClick={()=>{setFilter(state);setOffset(0);}}>
                {labels[state]||"All"} <span>{queue.counts?.[state]||0}</span>
              </button>
            ))}
          </div>
          <p className={styles.queueCount}>Showing documents {queue.total?offset+1:0}–{Math.min(offset+50,queue.total)} of {queue.total} in this category.</p>
          {loading?<p role="status" className={styles.empty}>Loading company documents…</p>:visible.length===0&&<p className={styles.empty}>No documents in this category.</p>}
          {canApprove&&visible.some(reviewable)&&<div className={styles.filters}>
            <button style={button} disabled={busy||new Set([...Object.keys(selected),...visible.filter(reviewable).map(r=>r.document_id)]).size>50}
              onClick={()=>{setAttested(false);setSelected(old=>({...old,...Object.fromEntries(visible.filter(reviewable).map(r=>[r.document_id,r]))}));}}>
              Select eligible entries on this page
            </button>
            <small>Up to 50 entries per batch. Purchases post first. Sales wait for verified stock.</small>
          </div>}
          {monthGroups.map(([month,rows])=>{
            const expanded=!collapsedMonths[month];
            const counts=rows.reduce<Record<string,number>>((summary,row)=>{
              summary[row.state]=(summary[row.state]||0)+1;
              return summary;
            },{});
            return <section key={month} className={styles.monthGroup} aria-label={`${monthLabel(month)} filing`}>
              <button type="button" className={styles.monthHeader} aria-expanded={expanded} aria-controls={`review-month-${month}`}
                onClick={()=>setCollapsedMonths(old=>({...old,[month]:expanded}))}>
                <span className={styles.monthChevron}><ChevronDown size={16} aria-hidden /></span>
                <span className={styles.monthTitle}>{monthLabel(month)}<small>{rows.length} {rows.length===1?"document":"documents"}</small></span>
                <span className={styles.monthStates}>{Object.entries(counts).map(([state,count])=>(
                  <span key={state}>{labels[state]||state} · {count}</span>
                ))}</span>
              </button>
              <ul id={`review-month-${month}`} role="list" className={styles.documentList} hidden={!expanded}>
                {expanded&&rows.map(row=>{
                  const evidenceOnly=row.state==="supporting_document"&&!row.voucher;
                  const issues=row.issues.filter(issue=>!evidenceOnly||issue.message!==evidenceNotice);
                  const jobMessage=otherIssues(row.latest_job?.message || "");
                  const showJobMessage=jobMessage&&!row.issues.some(issue=>otherIssues(issue.message)===jobMessage)&&(!evidenceOnly||jobMessage!==evidenceNotice);
                  return <li key={row.document_id} className={styles.documentRow} data-active={active===row.document_id}>
                    <div className={styles.rowMain}>
                      {canApprove&&row.voucher&&<input aria-label={`Select reviewed ${row.file_name}`} type="checkbox"
                        disabled={!reviewable(row)||busy||(batch.length>=50&&!selected[row.document_id])} checked={!!selected[row.document_id]}
                        onChange={e=>{
                          const checked=e.target.checked;
                          setSelected(old=>{
                            const next={...old};
                            if(checked&&row.fingerprint)next[row.document_id]=row;
                            else delete next[row.document_id];
                            return next;
                          });
                          setAttested(false);
                        }}/>}
                      <button type="button" className={styles.documentSelect} aria-pressed={active===row.document_id}
                        aria-controls="source-and-proposed-entry" onClick={()=>{setActive(row.document_id);setError("");}}>
                        <span className={styles.documentIcon}><FileText size={16} aria-hidden /></span>
                        <span className={styles.documentIdentity}>
                          <strong>{row.file_name}</strong>
                          <span className={styles.documentParty}>{row.voucher?.party||row.document_type?.replaceAll("_"," ")||"Processing"}</span>
                        </span>
                        <span className={styles.documentMeta}>
                          {row.voucher&&<span className={styles.amount}>{row.voucher.currency||"AED"} {Number(row.voucher.amount).toLocaleString(undefined,{minimumFractionDigits:2})}</span>}
                          <span className={styles.badge} data-state={row.state}>{evidenceOnly?"Evidence only":labels[row.state]||row.state}</span>
                          {row.voucher&&!["posted","posting"].includes(row.state)&&(
                            <span className={styles.badge} data-state={row.reviewed?"reviewed":"not-reviewed"} aria-label={row.reviewed?"Proposal reviewed":"Proposal not reviewed"}>
                              {row.reviewed?"Reviewed":"Not reviewed"}
                            </span>
                          )}
                        </span>
                        <ChevronRight size={16} className={styles.rowChevron} aria-hidden />
                      </button>
                    </div>
                    {(issues.length>0||showJobMessage)&&<div className={styles.rowNotes}>
                      {issues.map((issue,index)=>otherIssues(issue.message) && <p key={index}>{otherIssues(issue.message)}</p>)}
                      {showJobMessage&&<p className={styles.jobMessage}>{jobMessage}</p>}
                    </div>}
                  </li>;
                })}
              </ul>
            </section>;
          })}
          <div style={{display:"flex",gap:8,marginTop:16}}><button style={button} disabled={offset===0||busy} onClick={()=>setOffset(Math.max(0,offset-50))}>Previous</button><button style={button} disabled={offset+50>=queue.total||busy} onClick={()=>setOffset(offset+50)}>Next</button></div>
          {canApprove&&<div style={{marginTop:20,borderTop:"1px solid #e2e8f0",paddingTop:16}}>
            {batch.length>0&&<>
              <details><summary>{batch.length} selected across all pages and filters</summary>
                <ul>{batch.map(r=><li key={r.document_id}>{r.file_name} · {r.voucher?.currency} {r.voucher?.amount}</li>)}</ul>
              </details>
              <button style={button} disabled={busy} onClick={()=>{setSelected({});setAttested(false);}}>Clear selection</button>
            </>}
            {missingReceipts.size>0&&<p role="status">Select the {missingReceipts.size} missing purchase invoice(s) listed on the sales, or refresh checks if already posted.</p>}
            <p>Posting to {workspaces.find(w=>w.id===client)?.pc_name||"the configured Tally PC"} · {workspaces.find(w=>w.id===client)?.tally_company||"Company not configured"}</p>
            <p><label><input type="checkbox" checked={attested} disabled={!batch.length||busy||missingReceipts.size>0} onChange={e=>setAttested(e.target.checked)}/> I reviewed the source documents and proposed accounting for the selected entries.</label></p>
            <p><button style={primary} disabled={!attested||!batch.length||busy||missingReceipts.size>0} onClick={()=>void approve()}>Approve & queue {batch.length} reviewed entries</button></p>
            <small>Approval authorizes automatic posting after stock verification. Changed proposals require a fresh review.</small>
          </div>}
        </div>
      </section>
        <section ref={detailPanel} id="source-and-proposed-entry" aria-label="Source and proposed entry" aria-live="polite" className={styles.panel}>
          {!item?<p>Select a document to compare its source and proposed entry.</p>:<><h2 className={styles.detailTitle}>{item.file_name}</h2>
            {!!item.source_checks?.length&&item.state==="needs_attention"&&<div style={{padding:12,background:"#fff8e9",color:"#814007",borderRadius:8,maxHeight:200,overflow:"auto"}}>
              <strong>Source checks</strong>
              {item.source_checks.map((issue,i)=><p key={i}>{issue.replaceAll("_"," ")}</p>)}
              <p>Open source fields for all checks and page evidence.</p>
            </div>}
            <div className={styles.detailLinks}><Link href={`/documents/${item.document_id}`}>Review / correct source fields</Link>{item.voucher&&<Link href={`/vouchers/${item.voucher.id}`}>Review full voucher</Link>}</div>
            {item.voucher&&!['posted','posting'].includes(item.state)&&<p role="status" style={{padding:10,borderRadius:8,color:item.reviewed?"#166534":"#92400e",background:item.reviewed?"#dcfce7":"#fef3c7"}}>{item.reviewed?"Reviewed and saved for the later batch approval.":"Not yet marked reviewed. Marking it reviewed keeps the voucher in Draft; it does not approve or post it."}{reviewable(item)&&<span> <button style={button} disabled={busy||!!item.reviewed||!item.fingerprint} onClick={()=>void markReviewed(item)}>{item.reviewed?"Review saved":"Mark proposal reviewed"}</button></span>}</p>}
            <div className={styles.comparison}><div>
            {preview&&(previewType==="pdf"?<iframe title="Source document preview" src={preview} style={{width:"100%",height:420,border:"1px solid #e2e8f0"}}/>:["png","jpg","jpeg","webp"].includes(previewType)?<img alt="Source document" src={preview} style={{maxWidth:"100%",maxHeight:500,objectFit:"contain"}}/>:<a href={preview} target="_blank" rel="noreferrer">Open source file</a>)}
            {item.state==='needs_attention'&&item.issues.some(i=>i.message.startsWith('The extracted document needs a field review'))&&<p><button style={button} disabled={busy||!preview} onClick={()=>void confirmFields(item)}>I checked the source fields, company and counterparty</button></p>}
            </div><div>
            {item.voucher&&<><h3>{item.voucher.type} · {item.voucher.date}</h3><p>{item.voucher.party} · {item.voucher.reference}</p>{item.voucher.original_invoice&&<p>Original invoice: {item.voucher.original_invoice}</p>}
              <div style={{overflowX:"auto"}}><table style={{width:"100%",borderCollapse:"collapse"}}><thead><tr><th style={{textAlign:"left"}}>Ledger</th><th>Debit</th><th>Credit</th><th>Bill</th></tr></thead><tbody>{item.voucher.entries.map((entry,i)=><tr key={i}><td style={{padding:"8px 0"}}>{entry.ledger_name}</td><td style={{textAlign:"right"}}>{entry.is_debit?Number(entry.amount).toFixed(2):"—"}</td><td style={{textAlign:"right"}}>{!entry.is_debit?Number(entry.amount).toFixed(2):"—"}</td><td>{entry.bill_ref||"—"}</td></tr>)}</tbody></table></div>
              <p>VAT: {item.voucher.vat} · Total: {item.voucher.amount} {item.voucher.currency}</p>{item.voucher.accounting_context&&<div style={{border:"1px solid #ccd6e7",padding:12,marginTop:12}}><p>Reviewed source: {item.voucher.accounting_context.source_total} {item.voucher.accounting_context.source_currency} · AED per source unit: {item.voucher.accounting_context.aed_per_unit}</p><p>Tax treatment: {item.voucher.accounting_context.terms?.tax_treatment?.replaceAll("_"," ")} · Workflow: {item.voucher.accounting_context.terms?.transaction_kind?.replaceAll("_"," ")}</p>{item.voucher.accounting_context.terms?.rate_evidence&&<p>Rate evidence: {item.voucher.accounting_context.terms.rate_evidence}</p>}{item.voucher.accounting_context.terms?.advance_reference&&<p>Original advance or retention: {item.voucher.accounting_context.terms.advance_reference}</p>}</div>}<p>{item.voucher.narration}</p>
              {!!item.voucher.stock_items.length&&<><h4>Stock</h4>{item.voucher.stock_items.map((stock,i)=><p key={i}>{String(stock.name)} · {String(stock.quantity)} {String(stock.per)} · {String(stock.godown||"")} {String(stock.batch||"")}</p>)}</>}
              {[...item.voucher.delivery_notes,...item.voucher.receipt_notes].map((note,i)=><p key={i}>Supporting movement: {String(note.delivery_note_no||note.receipt_note_no)} · {String(note.date)}</p>)}
              {canApprove&&item.state!=='posted'&&["verification_failed","approved","queued_for_tally","posting_to_tally","synced_to_tally","posted_to_tally"].includes(item.voucher.status)&&<button style={button} disabled={busy} onClick={()=>void recover(item.voucher!.id)}>Verify / resume existing posting</button>}
              {canApprove&&["approved","queued_for_tally"].includes(item.voucher.status)&&<p><button style={button} disabled={busy} onClick={()=>void withdraw(item.voucher!.id)}>Withdraw approval for correction</button></p>}
              {item.state==='needs_attention'&&['draft','pending_approval'].includes(item.voucher.status)&&<p><button style={button} disabled={busy} onClick={()=>void rebuild(item.document_id)}>Prepare fresh draft from source</button></p>}
            </>}
            </div></div>
          </>}
        </section>
      </>}
    </main></div>;
}
