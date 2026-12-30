"use client";
import {useEffect,useState} from "react";
import Link from "next/link";
import {CircleCheck,MessageCircleQuestion,Upload} from "lucide-react";
import {api} from "@/lib/api";
import styles from "./month-close.module.css";

export type Check={key:string;title:string;why:string;action:"upload"|"statement"|null;documents:{id:string;file:string;what?:string}[];
  options:{value:string;label:string}[];answer:{value:string;by:string;at:string}|null};
export type Guide={received:{name:string;count:number}[];items:Check[];open:number};
export type Asked={text:string;by:string;at:string;reply:string|null;replied_by:string|null};
export type Ask={title:string|null;why:string|null;fields:{name:string;label:string;value:string}[];confirm:boolean;seen:string|null;fingerprint:string};

/** Step 1. Says what arrived and what looks missing. It never says the month is complete. */
export function DocumentsStep({guide,busy,upload,answer}:{guide?:Guide;busy:boolean;upload:()=>void;answer:(key:string,value:string|null)=>void}){
  if(!guide)return <p role="status">Looking through this month&apos;s documents…</p>;
  const open=guide.items.filter(i=>!i.answer),answered=guide.items.filter(i=>i.answer);
  return <>
    <ul className={styles.received} aria-label="Documents received">{guide.received.map(r=><li key={r.name}><strong>{r.count}</strong> {r.name}</li>)}</ul>
    {open.length?<ul className={styles.checks}>{open.map(i=><li key={i.key}>
      <h4>{i.title}</h4><p>{i.why}</p>
      {i.documents.length>0&&<p>{i.documents.map((d,n)=><span key={d.id}>{n>0&&", "}<Link href={`/documents/${d.id}`}>{d.file}</Link></span>)}</p>}
      <div className={styles.buttons}>
        {i.options.map(o=><button key={o.value} disabled={busy} onClick={()=>answer(i.key,o.value)}>{o.label}</button>)}
        {i.action==="upload"&&<button disabled={busy} onClick={upload}><Upload size={15}/> Upload files</button>}
        {i.action==="statement"&&<Link className={styles.action} href="/bank-rec">Upload the bank statement</Link>}
      </div></li>)}</ul>
      :<p className={styles.note}><CircleCheck size={16}/> You answered everything, and Jaxfor found no other gaps in what was uploaded.</p>}
    {answered.length>0&&<details><summary>Your answers ({answered.length})</summary><ul className={styles.rows}>{answered.map(i=><li key={i.key}>
      <div><strong>{i.title}</strong><small>{i.options.find(o=>o.value===i.answer!.value)?.label} · {i.answer!.by}</small></div>
      <button disabled={busy} onClick={()=>answer(i.key,null)}>Change<span className={styles.hidden}> answer: {i.title}</span></button></li>)}</ul></details>}
  </>;
}

/** Mount with a key per document, so each one starts clean. */
export function SourcePreview({id,file}:{id:string;file:string}){
  const [url,setUrl]=useState(""),[failed,setFailed]=useState(false);
  useEffect(()=>{
    let stopped=false;
    api.get<{url:string}>(`/api/v1/documents/${id}/file-url`).then(r=>{if(!stopped)setUrl(r.url);}).catch(()=>{if(!stopped)setFailed(true);});
    return()=>{stopped=true;};
  },[id]);
  const image=/\.(png|jpe?g|webp)$/i.test(file);
  return <figure className={styles.preview}>
    <figcaption>{file} <Link href={`/documents/${id}`}>Open full page<span className={styles.hidden}> for {file}</span></Link></figcaption>
    {failed?<p>The preview could not load. Open the full page to see the document.</p>:!url?<p>Loading the document…</p>
      // eslint-disable-next-line @next/next/no-img-element
      :image?<img src={url} alt={`Document ${file}`}/>:<iframe src={url} title={`Document ${file}`}/>}
  </figure>;
}

/** The few readings that can settle a stop. Saving sends only what changed. */
export function FieldsForm({ask,busy,save,confirm}:{ask:Ask;busy:boolean;save:(changes:Record<string,string>)=>void;confirm:()=>void}){
  const [values,setValues]=useState<Record<string,string>>({});
  const changes=Object.fromEntries(ask.fields.filter(f=>values[f.name]!==undefined&&values[f.name].trim()!==f.value).map(f=>[f.name,values[f.name].trim()]));
  const changed=Object.keys(changes).length>0;
  return <form className={styles.decision} onSubmit={e=>{e.preventDefault();if(changed)save(changes);}}>
    {ask.fields.map(f=><label key={f.name}>{f.label}
      <input value={values[f.name]??f.value} placeholder="Jaxfor found nothing here" type={/_date$/.test(f.name)?"date":"text"} maxLength={500}
        onChange={e=>setValues({...values,[f.name]:e.target.value})}/></label>)}
    <div className={styles.buttons}>
      {ask.fields.length>0&&<button type="submit" className={changed?styles.primary:undefined} disabled={busy||!changed}>Save corrections</button>}
      {ask.confirm&&<button type="button" disabled={busy||changed} onClick={confirm}>Everything matches the document</button>}
    </div>
  </form>;
}

/** Park a question for the CA, or answer one. Neither releases the document. */
export function AskCa({asked,admin,busy,send}:{asked?:Asked|null;admin:boolean;busy:boolean;send:(text:string,reply:boolean)=>Promise<boolean>}){
  const [text,setText]=useState("");
  const replying=admin&&!!asked&&!asked.reply;
  const form=<form className={styles.ask} onSubmit={async e=>{e.preventDefault();if(text.trim()&&await send(text.trim(),replying))setText("");}}>
    <label>{replying?"Your reply":"What are you unsure about?"}
      <textarea rows={2} maxLength={800} value={text} onChange={e=>setText(e.target.value)}/></label>
    <button disabled={busy||!text.trim()}>{replying?"Send reply":"Send to the CA"}</button></form>;
  return <div className={styles.thread}>
    {asked&&<><p><strong>{asked.by} asked:</strong> {asked.text}</p>
      {asked.reply?<p><strong>{asked.replied_by} replied:</strong> {asked.reply}</p>:!admin&&<p>Waiting for the CA. You can carry on with the other questions.</p>}</>}
    {replying?form:!admin&&<details><summary><MessageCircleQuestion size={16}/> {asked?"Ask something else":"Not sure? Ask the CA"}</summary>{form}</details>}
  </div>;
}
