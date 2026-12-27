"use client"
import {useEffect,useState,useRef} from "react"
import {api} from "@/lib/api"
import {Topbar} from "@/components/layout/topbar"
import {Answers} from "./answers"
import {Results} from "./results"
import {Action,Answer,Doc,Group,Home,human,message,Mode,modes,person,root,Run,Summary} from "./contracts"
import "./validation.css"

function Picker({company,group,update}:{company:Home["companies"][number],group?:Group,update:(g:Group)=>void}){
 const [offset,page]=useState(0),[query,search]=useState("")
 const [data,set]=useState<{documents:Doc[],more:boolean}>()
 const [error,fail]=useState("")
 useEffect(()=>{
  const controller=new AbortController()
  const timer=setTimeout(()=>api.get<{documents:Doc[],more:boolean}>(root+"/company/"+company.id+"?offset="+offset+"&search="+encodeURIComponent(query),controller.signal)
   .then(x=>{set(x);fail("")}).catch(e=>{if(!controller.signal.aborted)fail(message(e))}),200)
  return ()=>{controller.abort();clearTimeout(timer)}
 },[company.id,offset,query])
 const g=group??{id:company.id,name:company.name,catalog:"",documents:[]}
 const selected=new Map(g.documents.map(d=>[d.id,d]))
 function pick(docs:Doc[],yes:boolean){
  for(const d of docs){if(yes)selected.set(d.id,d);else selected.delete(d.id)}
  update({...g,documents:[...selected.values()]})
 }
 return <details className="va-company"><summary>{company.name} · {g.documents.length} of {company.count} selected</summary>
 <div className="va-row"><label>Company setup<select value={g.catalog} onChange={e=>update({...g,catalog:e.target.value})}><option value="">Choose setup</option><option value="cold">Cold · no prior learning</option><option value="established">Established · existing setup</option></select></label>
 <label>Find an original<input value={query} onChange={e=>{search(e.target.value);page(0);set(undefined)}} placeholder="File name"/></label></div>
 {error&&<p role="alert">{error}</p>}
 {data&&<><div className="va-row"><button onClick={()=>pick(data.documents,true)}>Select page ({data.documents.length})</button>
 <button onClick={()=>pick(data.documents,false)}>Clear page</button>
 <button disabled={!offset} onClick={()=>{page(offset-100);set(undefined)}}>Previous</button>
 <button disabled={!data.more} onClick={()=>{page(offset+100);set(undefined)}}>Next</button></div>
 <div className="va-files">{data.documents.map(d=><label key={d.id}><input type="checkbox" checked={selected.has(d.id)} onChange={e=>pick([d],e.target.checked)}/>{d.name} <small>{d.hash.slice(0,8)}</small></label>)}</div></>}
 </details>
}

function Setup({home,busy,create}:{home:Home,busy:boolean,create:(body:unknown)=>void}){
 const [groups,setGroups]=useState<Record<string,Group>>({})
 const [name,setName]=useState(""),[mode,setMode]=useState<Mode>("current")
 const [expanded,toggle]=useState<string[]>([])
 const selected=Object.values(groups).filter(g=>g.documents.length)
 const count=selected.reduce((n,g)=>n+g.documents.length,0)
 return <><h2>1. Select companies and originals</h2>
 <p>Compare up to 200 files across 20 workspaces per run. Use another run for larger batches. Only active files with recorded hashes are available.</p>
 <label>Run name<input placeholder="June holdout review" value={name} maxLength={120} onChange={e=>setName(e.target.value)}/></label>
 {home.companies.map(c=><div key={c.id}>{expanded.includes(c.id)?
 <Picker company={c} group={groups[c.id]} update={g=>setGroups(prev=>({...prev,[g.id]:g}))}/>:
 <button className="va-company" disabled={!c.count} onClick={()=>toggle([...expanded,c.id])}>＋ {c.name} · {c.count} originals</button>}</div>)}
 {!home.companies.length&&<p>Add a company and upload its original documents first.</p>}
 <h2>2. Choose the assessment</h2>
 <div className="va-grid">{(Object.keys(modes) as Mode[]).map(k=><button key={k} aria-pressed={mode===k} className="va-choice" onClick={()=>setMode(k)}><b>{modes[k][0]}</b>{modes[k][1]}</button>)}</div>
 <div className="va-row"><strong>{selected.length} companies · {count} documents</strong>
 <button className="va-primary" disabled={busy||!name.trim()||!count||count>200||selected.length>20||selected.some(g=>!g.catalog)}
 onClick={()=>create({name,mode,groups:selected.map(g=>({id:g.id,catalog:g.catalog,documents:g.documents.map(d=>d.id)}))})}>Prepare answers</button></div>
 {selected.some(g=>!g.catalog)&&<p>Choose a setup for every selected company.</p>}</>
}

function Review({run,home,busy,save,action,dirty,edit}:{dirty:boolean,edit:(value:boolean)=>void,run:Run,home:Home,busy:boolean,save:(a:Record<string,Answer>)=>Promise<boolean>,action:Action}){
 const [note,setNote]=useState(""),[attested,confirm]=useState(false),[paid,consent]=useState(false)
 const owner=run.author===home.me,draft=run.state==="draft",submitted=run.state==="submitted"
 const waiting=["running","queued"].includes(run.state),final=["complete","failed","cancelled"].includes(run.state)
 const charges=["provider","full"].includes(run.mode)
 const review=home.admin&&!owner&&submitted
 return <>
 <div className="va-row"><h2>{run.name}</h2><span className="va-state">{human(run.state)}</span></div>
 <p>{modes[run.mode][0]} · {run.total} originals · Prepared by {person(home,run.author)}{run.reviewer&&" · Approved by "+person(home,run.reviewer)}</p>
 {run.pin&&<details><summary>Frozen answers and release</summary><p>{run.pin}</p><p>{run.release??"Awaiting execution"}</p></details>}
 {(draft||submitted||run.state==="approved")&&<>
 <h3>{draft?"3. Prepare expected answers":"4. Independent review"}</h3>
 {run.events.filter(e=>e.action==="return").slice(-1).map(e=><p key={e.version} className="va-warn">Returned for correction · {e.note}</p>)}
 <Answers dirty={dirty} edit={v=>{edit(v);confirm(false)}} run={run} canEdit={owner&&draft} busy={busy} save={save}/>
 {(review||owner&&draft)&&<><label className="va-confirm"><input type="checkbox" disabled={dirty||busy} checked={attested} onChange={e=>confirm(e.target.checked)}/>{review?"I independently checked all expected answers against originals and supporting records.":"I verified the saved answers independently of the AI predictions."}</label>
 {draft?<button className="va-primary" disabled={busy||dirty||!attested||Object.keys(run.answers).length!==run.total} onClick={()=>action("submit",{attested})}>Submit to senior reviewer</button>:
 <div className="va-row"><input value={note} onChange={e=>setNote(e.target.value)} placeholder="Reason for correction"/>
 <button disabled={busy||!note.trim()} onClick={()=>action("return",{note})}>Return for correction</button>
 <button className="va-primary" disabled={busy||dirty||!attested} onClick={()=>action("approve",{attested})}>Freeze expected answers</button></div>}</>}
 {submitted&&!review&&<p>A different firm administrator must open this run and approve the saved answers.</p>}
 {run.state==="approved"&&(home.admin?<><h3>5. Run validation</h3><p>{modes[run.mode][1]}</p>
 {charges&&<label className="va-confirm"><input type="checkbox" checked={paid} onChange={e=>consent(e.target.checked)}/>I authorize sending {run.total} original files to the configured AI provider. This uses processing allowance and may incur charges.</label>}
 <button className="va-primary" disabled={busy||charges&&!paid} onClick={()=>action("start",{paid})}>Run validation</button></>:<p>A firm admin can now start this assessment.</p>)}</>}
 {waiting&&<div role="status"><progress value={run.progress} max={100}/><p>{run.progress}% · You may leave this page and return via history.</p></div>}
 {run.state==="failed"&&<p role="alert">{run.events.at(-1)?.note}</p>}
 {run.report&&<Results run={run} home={home} action={action} busy={busy}/>}
 <div className="va-row">{final?<button onClick={()=>action("repeat")} disabled={busy}>Create retest draft</button>:
 (owner||home.admin)&&<button disabled={busy} onClick={()=>{if(window.confirm("Cancel this run? In-flight provider requests may still be billed."))void action("cancel")}}>Cancel run</button>}</div>
 <details><summary>Activity history ({run.events.length})</summary>{[...run.events].reverse().map(e=><p key={e.version}><b>{human(e.action)}</b> · {person(home,e.actor)} · {new Date(e.at).toLocaleString()} {e.note}</p>)}</details>
 </>
}

export default function ValidationPage(){
 const [home,setHome]=useState<Home>(),[run,setRun]=useState<Run>(),[newRun,start]=useState(false)
 const [error,fail]=useState(""),[busy,lock]=useState(false),[offset,page]=useState(0)
 const [dirty,edit]=useState(false)
 useEffect(()=>{
  if(!dirty)return
  const warn=(e:BeforeUnloadEvent)=>{e.preventDefault();e.returnValue=true}
  window.addEventListener("beforeunload",warn)
  return ()=>window.removeEventListener("beforeunload",warn)
 },[dirty])
 const guard=useRef(false)
 async function perform(fn:()=>Promise<void>){
  if(guard.current)return false
  guard.current=true;lock(true);fail("")
  try{await fn();return true}catch(e){fail(message(e));return false}finally{guard.current=false;lock(false)}
 }
 async function load(id:string){setRun(await api.get<Run>(root+"/"+id));start(false)}
 function history(n:number){void perform(async()=>{const data=await api.get<Home>(root+"?offset="+n);setHome(data);page(n);start(false);setRun(undefined)})}
 useEffect(()=>{const ctrl=new AbortController();api.get<Home>(root,ctrl.signal).then(setHome).catch(e=>{if(!ctrl.signal.aborted)fail(message(e))});return ()=>ctrl.abort()},[])
 useEffect(()=>{
  if(!run||!["queued","running"].includes(run.state))return
  const timer=setInterval(()=>{if(!guard.current)void perform(()=>load(run.id))},4000)
  return ()=>clearInterval(timer)
 },[run])
 const action:Action=async(action,data={})=>{if(run)await perform(async()=>{
  const response=await api.post<Summary>(root+"/"+run.id+"/actions",{action,version:run.version,...data})
  await load(response.id);edit(false)
 })}
 return <><Topbar title="AI Accuracy & Validation" subtitle="Check AI results against independently reviewed answers."/>
 <main className="va"><div className="va-row">
 <button disabled={busy||dirty} onClick={()=>history(0)}>Run history</button>
 {run&&<button disabled={busy||dirty} onClick={()=>perform(()=>load(run.id))}>Refresh</button>}
 {home&&!run&&!newRun&&<button disabled={busy} className="va-primary" onClick={()=>start(true)}>New benchmark</button>}</div>
 {error&&<div role="alert">{error}</div>}
 <section>
 {!home&&!error&&<p role="status">Loading workspaces…</p>}
 {home&&(run?<Review dirty={dirty} edit={edit} key={run.id+run.state+run.version} run={run} home={home} busy={busy} action={action} save={answers=>perform(async()=>{
  await api.put(root+"/"+run.id,{version:run.version,answers});await load(run.id);edit(false)
 })}/>:newRun?<Setup home={home} busy={busy} create={data=>perform(async()=>load((await api.post<Summary>(root,data)).id))}/>:
 <><h2>Validation history</h2><p>Review expected answers first. Each run preserves its own report and never posts to Tally.</p>
 {!home.history.length&&<h3>No runs yet. Choose New benchmark to select originals.</h3>}
 {home.history.map(h=><button className="va-history" key={h.id} disabled={busy} onClick={()=>perform(()=>load(h.id))}><span><b>{h.name}</b><small>{modes[h.mode][0]} · {h.total} files · {new Date(h.created).toLocaleString()}</small></span><span className="va-state">{human(h.state)} ›</span></button>)}
 {(offset>0||home.more)&&<div className="va-row"><button disabled={busy||!offset} onClick={()=>history(offset-25)}>Previous</button><button disabled={busy||!home.more} onClick={()=>history(offset+25)}>Next</button></div>}</>)}
 </section></main></>
}
