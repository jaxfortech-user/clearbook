"use client";

import { useState } from "react";
import {api} from "@/lib/api";

type Check = {field:string; value?:string; strength:number; reason:string; corrected:boolean;
  evidence?:{page:number; box:number[]; text:string}|null};
export type Report = {
  profile:{format:string; pages?:number; writing:string; scripts:string[]; language:string; route?:string};
  fields:Check[]; issues:string[]; blocked:boolean;
  memory:{verified_documents?:number; suggestions?:{description:string; kind:string; name:string}[]};
};

export default function FieldChecks({report,url,id,allowed}:{report:Report;url?:string;id:string;allowed?:boolean}) {
  const [permission,setPermission]=useState(allowed);
  const [saving,setSaving]=useState(false);
  const [error,setError]=useState("");
  const [preview,setPreview]=useState(url);
  async function changeLearning(){
    setSaving(true);
    setError("");
    try{
      const result=await api.put<{allowed:boolean}>(`/api/v1/documents/${id}/learning`,{allowed:!permission});
      setPermission(result.allowed);
    }catch{setError("Could not update the learning preference.")}
    finally{setSaving(false)}
  }
  async function showEvidence(f:Check){
    setSelected(f);
    if(!preview){
      try{setPreview((await api.get<{url:string}>(`/api/v1/documents/${id}/file-url`)).url)}
      catch{setError("Could not load the original document.")}
    }
  }
  const {profile,fields,issues,memory}=report;
  const [all,setAll]=useState(false);
  const [selected,setSelected]=useState<Check>();
  const flagged=fields.filter(f=>f.reason);
  const visible=all||!flagged.length?fields:flagged;
  const source=selected?.evidence;
  return <section aria-label="Document intelligence" style={{background:"white",border:"1px solid #dfe6f1",padding:20,borderRadius:14,marginBottom:16,color:"#182d54",fontSize:14}}>
    <h2 style={{fontSize:18,fontWeight:700}}>Document intelligence</h2>
    <p style={{margin:"6px 0 14px"}}>{[profile.format,profile.pages&&`${profile.pages} page(s)`,profile.writing,profile.language,...profile.scripts].filter(Boolean).join(" · ")}</p>
    {!!issues.length&&<div style={{padding:12,background:"#fff7e4",color:"#814007",borderRadius:8,maxHeight:160,overflow:"auto"}}>
      <strong>{report.blocked?"Separate invoice check required":"Check against the original"}</strong>
      {issues.map((issue,i)=><p key={i}>{issue.replaceAll("_"," ")}</p>)}
    </div>}
    {error&&<p role="alert">{error}</p>}
    {permission!==undefined&&<p style={{marginTop:12}}><label><input type="checkbox" disabled={saving} checked={permission} onChange={()=>void changeLearning()}/> Allow this company to use this document for future suggestions after verified posting</label></p>}
    {!!memory.verified_documents&&<p style={{marginTop:12}}>History from {memory.verified_documents} verified documents in this company. Confirm each suggestion before use.</p>}
    {memory.suggestions?.map((s,i)=><p key={i}>{s.description} · Suggested {s.kind.toLowerCase()} <strong>{s.name}</strong></p>)}
    <p style={{margin:"14px 0"}}>Evidence strength measures source matches. Check that each match belongs to the right field.</p>
    {!!flagged.length&&<label><input type="checkbox" checked={all} onChange={e=>setAll(e.target.checked)}/> Show all {fields.length} fields</label>}
    {source&&<aside style={{padding:12,background:"#f2f6ff",marginTop:8}}>
      <strong>{selected?.field.replaceAll("_"," ")}</strong>
      <p dir="auto">{source.text}</p>
      {source.box.length===4&&<p>Location from upper left · {Math.round(100*source.box[0])}% across, {Math.round(100*source.box[1])}% down</p>}
      {preview&&<a style={{textDecoration:"underline"}} target="_blank" rel="noreferrer" href={source.page?preview+"#page="+source.page:preview}>Open original {source.page?"· page "+source.page:""}</a>}
    </aside>}
    <div style={{maxHeight:300,overflow:"auto"}}>
      {visible.map(f=><div key={f.field} style={{display:"flex",flexWrap:"wrap",gap:10,padding:"10px 0",borderBottom:"1px solid #e6ebf3"}}>
        <span style={{flex:"1 1 155px"}}>{f.field.replace(/^line_items\.(\d+)\./,(_,i)=>"Line "+(Number(i)+1)+" · ").replaceAll("_"," ")}{f.corrected?" (edited)":""}</span>
        <b dir="auto" style={{overflowWrap:"anywhere",maxWidth:"100%"}}>{f.value}</b>
        <span>{f.strength}/100</span>
        {f.evidence?<button type="button" style={{textDecoration:"underline",color:"#2e50bc"}} onClick={()=>void showEvidence(f)}>View evidence</button>:<span>{f.reason}</span>}
      </div>)}
    </div>
  </section>;
}
