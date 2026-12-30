"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Archive, Loader2, RotateCcw, Trash2, X } from "lucide-react";
import { api, type Client } from "@/lib/api";
import { getAuthUser } from "@/lib/auth";
import styles from "./company-lifecycle.module.css";

type Archived={id:string;name:string;trn:string;is_test:boolean|null;archived:boolean;counts:{documents:number;vouchers:number;parties:number};in_tally:number;blocked:string[];keep_until:string|null};
type Erased={id:string;name:string;was_test:boolean;by:string;at:string;counts:Record<string,number>;files_state:"removed"|"recoverable"|"pending";files_left:number;files_message:string};
const path=(id:string,action:string)=>`/api/v1/clients/${id}/${action}`;
const said=(e:unknown,other:string)=>e instanceof Error?e.message:other;
const many=(n:number,word:string,words=word+"s")=>`${n} ${n===1?word:words}`;

export const isCaAdmin=()=>getAuthUser()?.role==="ca_admin";

function Dialog({title,icon,danger,busy,onClose,children}:{title:string;icon:ReactNode;danger?:boolean;busy:boolean;onClose:()=>void;children:ReactNode}){
  useEffect(()=>{
    const key=(e:KeyboardEvent)=>{if(e.key==="Escape"&&!busy)onClose();};
    window.addEventListener("keydown",key);
    return()=>window.removeEventListener("keydown",key);
  },[busy,onClose]);
  return <div className={styles.backdrop} onClick={()=>{if(!busy)onClose();}}>
    <div className={styles.dialog} role="dialog" aria-modal="true" aria-label={title} onClick={e=>e.stopPropagation()}>
      <header><span className={styles.icon} data-danger={danger||undefined} aria-hidden>{icon}</span><h2>{title}</h2>
        <button type="button" className={styles.close} aria-label="Close" disabled={busy} onClick={onClose}><X size={16} aria-hidden/></button></header>
      {children}
    </div>
  </div>;
}

export function ArchiveCompany({client,onClose,onArchived}:{client:Pick<Client,"id"|"name">;onClose:()=>void;onArchived:()=>void}){
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  const archive=async()=>{
    setBusy(true);setError("");
    try{await api.post(path(client.id,"archive"),{});onArchived();}
    catch(e){setError(said(e,"The company was not archived. Try again."));setBusy(false);}
  };
  return <Dialog title="Archive company" icon={<Archive size={17}/>} busy={busy} onClose={onClose}>
    <p><strong>{client.name}</strong> and its documents and vouchers will be hidden from every list. Nothing is deleted, and you can restore it at any time.</p>
    <p className={styles.quiet}>To erase a company for good, archive it first. Then find it under Archived companies on the Clients page.</p>
    {error&&<p role="alert" className={styles.error}>{error}</p>}
    <footer><button type="button" disabled={busy} onClick={onClose}>Cancel</button>
      <button type="button" className={styles.primary} disabled={busy} onClick={()=>void archive()}>{busy?"Archiving…":"Archive company"}</button></footer>
  </Dialog>;
}

/** Marking an older company as a test, or erasing one. Both need the full company name. */
function TypedAction({row,action,onClose,onDone}:{row:Archived;action:"mark-test"|"erase";onClose:()=>void;onDone:(message:string)=>void}){
  const [typed,setTyped]=useState(""),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const erase=action==="erase",ready=typed.trim()===row.name.trim();
  const send=async()=>{
    setBusy(true);setError("");
    try{
      const answer=await api.post<{message?:string;files_message?:string}>(path(row.id,action),{name:typed});
      onDone(erase?`${row.name} is erased. ${answer.files_message||""}`:answer.message||"Saved.");
    }catch(e){setError(said(e,"Nothing was changed. Try again."));setBusy(false);}
  };
  return <Dialog title={erase?"Erase company for good":"Mark as a test company"} danger={erase} icon={erase?<Trash2 size={17}/>:<Archive size={17}/>} busy={busy} onClose={onClose}>
    {erase?<>
      <p>This permanently deletes everything Jaxfor holds for <strong>{row.name}</strong>. It cannot be undone.</p>
      <ul className={styles.counts}><li>{many(row.counts.documents,"document")} and their files</li><li>{many(row.counts.vouchers,"voucher")}</li>
        <li>{many(row.counts.parties,"customer or supplier","customers and suppliers")}</li><li>Ledgers, answers, policies, chats and history</li></ul>
      <p className={styles.warn}>{row.in_tally?`${many(row.in_tally,"entry","entries")} stay in Tally. `:""}Jaxfor does not change Tally. Delete the Tally company yourself if you want to start again.</p>
    </>:<p>Use this only for a made-up company. A test company can be erased at any time, even when a real company&apos;s records would have to be kept. <strong>You cannot change this back.</strong></p>}
    <label className={styles.typed}>Type <strong>{row.name}</strong> to confirm
      <input value={typed} autoFocus autoComplete="off" spellCheck={false} disabled={busy} onChange={e=>setTyped(e.target.value)}/></label>
    {error&&<p role="alert" className={styles.error}>{error}</p>}
    <footer><button type="button" disabled={busy} onClick={onClose}>Cancel</button>
      <button type="button" className={erase?styles.danger:styles.primary} disabled={busy||!ready} onClick={()=>void send()}>
        {busy?<><Loader2 size={13} className={styles.spin} aria-hidden/>{erase?"Erasing…":"Saving…"}</>:erase?"Erase for good":"Mark as test"}</button></footer>
  </Dialog>;
}

export function ArchivedCompanies({version,onRestored}:{version:number;onRestored:()=>void}){
  const [data,setData]=useState<{companies:Archived[];erased:Erased[]}|null>(null);
  const [error,setError]=useState(""),[done,setDone]=useState(""),[busy,setBusy]=useState("");
  const [open,setOpen]=useState<{row:Archived;action:"mark-test"|"erase"}|null>(null);
  const load=useCallback(()=>{
    api.get<{companies:Archived[];erased:Erased[]}>("/api/v1/clients/archived").then(d=>{setData(d);setError("");})
      .catch(e=>setError(said(e,"Archived companies could not be loaded.")));
  },[]);
  useEffect(()=>{load();},[load,version]);
  const run=async(key:string,action:()=>Promise<string>)=>{
    setBusy(key);setError("");setDone("");
    try{setDone(await action());load();}catch(e){setError(said(e,"Nothing was changed. Try again."));}
    finally{setBusy("");}
  };
  const restore=(row:Archived)=>run(row.id,async()=>{const r=await api.post<{message:string}>(path(row.id,"restore"),{});onRestored();return r.message;});
  const retry=(row:Erased)=>run(row.id,async()=>`${row.name}: ${(await api.post<Erased>(`/api/v1/clients/erasures/${row.id}/files`,{})).files_message}`);
  if(!data)return error?<p role="alert" className={styles.error}>{error}</p>:null;
  if(!data.companies.length&&!data.erased.length)return null;
  return <section className={styles.archived} aria-labelledby="archived-companies">
    <h2 id="archived-companies"><Archive size={17} aria-hidden/> Archived companies</h2>
    {error&&<p role="alert" className={styles.error}>{error}</p>}
    {done&&<p role="status" className={styles.done}>{done}</p>}
    {!data.companies.length&&<p className={styles.quiet}>No archived companies.</p>}
    <ul className={styles.list}>{data.companies.map(row=><li key={row.id}>
      <div><strong>{row.name}</strong> {row.is_test&&<span className={styles.badge}>Test</span>}
        <small>{row.trn?`TRN ${row.trn} · `:""}{many(row.counts.documents,"document")}, {many(row.counts.vouchers,"voucher")}</small>
        {row.blocked.length>0&&<small className={styles.kept}>Cannot be erased. {row.blocked.join(" ")}</small>}</div>
      <div className={styles.buttons}>
        <button type="button" disabled={!!busy} aria-label={`Restore ${row.name}`} onClick={()=>void restore(row)}><RotateCcw size={14} aria-hidden/> Restore</button>
        {row.is_test===null&&<button type="button" disabled={!!busy} aria-label={`Mark ${row.name} as a test company`} onClick={()=>setOpen({row,action:"mark-test"})}>Mark as test</button>}
        {!row.blocked.length&&<button type="button" className={styles.erase} disabled={!!busy} aria-label={`Erase ${row.name}`} onClick={()=>setOpen({row,action:"erase"})}><Trash2 size={14} aria-hidden/> Erase</button>}
      </div></li>)}</ul>
    {data.erased.length>0&&<details className={styles.history}><summary>Erased companies ({data.erased.length})</summary>
      <ul className={styles.list}>{data.erased.map(row=><li key={row.id}><div><strong>{row.name}</strong> {row.was_test&&<span className={styles.badge}>Test</span>}
        <small>Erased {new Date(row.at+"Z").toLocaleString("en-GB",{day:"numeric",month:"short",year:"numeric",hour:"2-digit",minute:"2-digit"})} by {row.by}</small>
        <small className={row.files_state==="removed"?undefined:styles.kept}>{row.files_message}</small></div>
        {row.files_state!=="removed"&&<div className={styles.buttons}><button type="button" disabled={!!busy} aria-label={`Remove files of ${row.name} again`} onClick={()=>void retry(row)}>Try files again</button></div>}</li>)}</ul></details>}
    {open&&<TypedAction key={open.row.id+open.action} {...open} onClose={()=>setOpen(null)} onDone={message=>{setOpen(null);setDone(message);load();}}/>}
  </section>;
}
