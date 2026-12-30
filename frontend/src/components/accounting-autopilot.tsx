"use client";
import {useEffect,useState} from "react";
import {ArrowRight, BookOpen, CircleCheck, History, Inbox, ListChecks, Sparkles, X} from "lucide-react";
import Link from "next/link";
import {api} from "@/lib/api";
import type {Comparisons} from "@/components/batch-comparisons";
import {MonthClose,type MonthTools} from "@/components/month-close";
import styles from "./accounting-autopilot.module.css";

export type View = "auto"|"guided"|"professional";
type Source = {id:string;file:string;position:number};
type Thread = {id:string;question:string;requested_by:string;answer?:string;answered_by?:string};
type Task = {id:string;version:string;code:string;category:string;title:string;guidance:string;
  message:string;documents:Source[];thread?:Thread};
type Snapshot = {company_id:string;source_version:string;relationship_version?:string|null;tasks:Task[];counts:Record<string,number>;setup:Record<string,string>;
  decision_counts?:{total:number;awaiting_answer:number;actionable:number}};
type Activity = {more:boolean;events:{id:string;actor:string;action:string;at:string;entity:string;entity_id:string;note?:string}[]};
type Analysis = Comparisons & {documents:number;summary:{conflicts:number;missing_support:number}};
const names:Record<string,string>={extraction_evidence:"Source check",inventory_decision:"Inventory",
  accounting_decision:"Accounting",bank_reconciliation:"Bank reconciliation",workflow_review:"Review",
  tally_setup:"Company setup",supporting_evidence:"Supporting document"};
const modes = [["auto","AI Autopilot",Sparkles],["guided","Guided Review",BookOpen],["professional","Professional Review",ListChecks]] as const;
const openQuestion=(t:Task)=>t.thread&&!t.thread.answer;
const readable=(name:string)=>name.replaceAll("_"," ");
const errorText=(e:unknown)=>e instanceof Error?e.message:"Unable to load the latest review.";
const root=(id:string)=>"/api/v1/accounting-review/"+encodeURIComponent(id)+"/autopilot";

export function useDecisions(client:string,revision:string){
  const [data,setData]=useState<Snapshot>();
  const [error,setError]=useState("");
  const [tick,reload]=useState(0);
  useEffect(()=>{
    let stopped=false,timer:ReturnType<typeof setTimeout>;
    if(!client){setData(undefined);return;}
    async function read(){
      try{
        const result=await api.get<Snapshot>(root(client));
        if(result?.company_id!==client||!Array.isArray(result.tasks))throw new Error("Company review is unavailable.");
        if(!stopped){setData(result);setError("");}
      }catch(e){if(!stopped){setError(errorText(e));setData(undefined);}}
      finally{if(!stopped)timer=setTimeout(read,20000);}
    }
    void read();
    return ()=>{stopped=true;clearTimeout(timer);};
  },[client,revision,tick]);
  return {data:data?.company_id===client?data:undefined,error,reload:()=>reload(n=>n+1)};
}

function Audit({client}:{client:string}){
  const [offset,setOffset]=useState(0),[activity,setActivity]=useState<Activity>(),[error,setError]=useState("");
  useEffect(()=>{
    let stale=false;
    setActivity(undefined);setError("");
    api.get<Activity>(root(client)+"/history?offset="+offset).then(r=>{if(!stale)setActivity(r);})
      .catch(e=>{if(!stale)setError(errorText(e));});
    return ()=>{stale=true;};
  },[client,offset]);
  if(error)return <p role="alert">{error}</p>;
  if(!activity)return <p>Loading history…</p>;
  return <div className={styles.box}>
    <h3>Workspace history</h3>
    {!activity.events.length&&<p>No recorded actions on this page.</p>}
    {activity.events.map(e=><div className={styles.row} key={e.id}>
      <div><b>{readable(e.action)}</b> · {e.actor||"System"}
      <small>{readable(e.entity)} · {e.entity_id}</small>{e.note&&<p>{e.note}</p>}</div>
      <small>{new Date(e.at+"Z").toLocaleString()}</small>
    </div>)}
    <div className={styles.buttons}>
      <button disabled={!offset} onClick={()=>setOffset(offset-25)}>Newer actions</button>
      <button disabled={!activity.more} onClick={()=>setOffset(offset+25)}>Older actions</button>
    </div>
  </div>;
}

type Props={
  client:string; view:View; change:(v:View)=>void; workspace:ReturnType<typeof useDecisions>;
  analysis?:Analysis; busy:boolean; admin:boolean; openSource:(d:Source)=>void;
  masters:()=>void; queue:(state:string)=>void; evidence:()=>void;
  revision:string; monthShown:boolean; showMonth:(shown:boolean)=>void; monthChanged:()=>void; month:MonthTools;
};

export function AccountingAutopilot({client,view,change,workspace,analysis,busy,admin,openSource,masters,queue,evidence,revision,monthShown,showMonth,monthChanged,month}:Props){
  const {data,error,reload}=workspace;
  const [history,setHistory]=useState(false),[inbox,setInbox]=useState(false);
  const [current,setCurrent]=useState(""),[search,setSearch]=useState("");
  const [sending,setSending]=useState(false),[feedback,setFeedback]=useState("");
  const tasks=data?.tasks||[],counts=data?.counts||{};
  const open=tasks.filter(openQuestion);
  const guided=inbox?open:tasks.filter(t=>!openQuestion(t));
  const index=Math.max(0,guided.findIndex(t=>t.id===current));
  const task=guided[index];
  const approvedCount=counts.posted||0;
  const preparing=(counts.preparing||0)+(counts.unprepared||0);
  const waiting=counts.waiting_for_documents||0,ready=counts.ready_for_review||0;
  const matched=analysis?.settlement_chains?.filter(c=>c.status==="matched").length||0;
  const movements=analysis?.bank_movements||[];
  const locks=busy||sending;
  function select(v:View,id="",questions=false){
    setCurrent(id);setInbox(questions);setHistory(false);setFeedback("");change(v);
  }
  function inspect(t:Task){select("guided",t.id,!!openQuestion(t));}
  async function submit(t:Task,text:string){
    if(sending||!text.trim())return;
    setSending(true);setFeedback("");
    try{
      await api.post(root(client)+"/messages",{task:t.id,version:t.version,text:text.trim(),reply_to:t.thread?.id});
      setFeedback(t.thread?"Answer recorded. The underlying check still needs to pass.":"Question saved in the shared review inbox.");
      setCurrent("");setInbox(false);change("guided");reload();
    }catch(e){setFeedback(errorText(e));reload();}
    finally{setSending(false);}
  }
  const conflicts=analysis?.summary.conflicts||0;
  const choices=tasks.filter(t=>[t.title,t.message,names[t.category],...t.documents.map(d=>d.file)].join(" ").toLowerCase().includes(search.trim().toLowerCase()));
  return <section className={styles.workspace} aria-label="Accounting workspace">
    <header className={styles.bar}>
      <div className={styles.modes}>{modes.filter(([key])=>key!=="guided"||!monthShown||view==="guided").map(([key,label,Icon])=>
        <button key={key} disabled={locks} aria-pressed={view===key} onClick={()=>select(key)}><Icon size={16}/>{key==="auto"&&monthShown?"Guided month":label}</button>)}</div>
      <div className={styles.buttons}>
        {(!monthShown||open.length>0)&&<button disabled={locks} onClick={()=>select("guided","",true)}><Inbox size={16}/> Review inbox ({data?.decision_counts?.awaiting_answer ?? open.length})</button>}
        <button aria-expanded={history} onClick={()=>setHistory(!history)}><History size={16}/> History</button>
      </div>
    </header>
    {history&&<Audit client={client}/>}
    {feedback&&<p role="status">{feedback}</p>}
    {view==="auto"&&<MonthClose client={client} admin={admin} revision={revision} tools={month} available={showMonth} changed={monthChanged}/>}
    {error?<div role="alert" className={styles.box}>{error} <button onClick={reload}>Retry overview</button></div>:
    !data?<p>Checking the workspace…</p>:<>
      {view==="auto"&&<details className={styles.overview} open={!monthShown||undefined} key={String(monthShown)}>
        <summary>All checks and document counts</summary>
        <div className={styles.hero}>
          <div><span><Sparkles size={16}/> Jaxfor AI Autopilot</span>
            <h2>{!counts.all?"Start with your documents":preparing?"Preparing your documents":
              guided.length?guided.length+" "+(guided.length===1?"decision needs":"decisions need")+" attention":
              open.length?"Waiting for senior review":conflicts?"Review reconciliation conflicts":ready?"Entries ready for review":waiting?"Waiting for supporting documents":
              counts.awaiting_purchase?"Waiting for purchase verification":counts.posting?"Tracking Tally posting":"No open document decisions"}</h2>
            <p>{!counts.all?"Upload sources in any order. Extraction and accounting checks start automatically.":
              "Extraction and preparation run in the background. Suggestions do not approve masters or post vouchers."}</p>
          </div>
          {!!counts.all&&<button disabled={locks} onClick={()=>guided.length?select("guided"):open.length?select("guided","",true):conflicts?evidence():queue(ready?"ready_for_review":waiting?"waiting_for_documents":"all")}>
            {guided.length?"Review decisions":open.length?"Open inbox":conflicts?"Compare conflicts":"View documents"} <ArrowRight size={17}/></button>}
        </div>
        <div className={styles.metrics}>
          {([["All documents",counts.all||0,"all"],["Preparing",counts.preparing||0,"preparing"],["Need attention",counts.needs_attention||0,"needs_attention"],["Ready for review",ready,"ready_for_review"],["Posted and verified",approvedCount,"posted"]] as const).map(([title,n,key])=>
            <button disabled={locks} key={key} onClick={()=>queue(key)}><small>{title}</small><strong>{n}</strong></button>)}
        </div>
        <div className={styles.columns}>
          <div className={styles.box}>
            <div className={styles.bar}><h3>Decisions by impact</h3><small>{data?.decision_counts?.total ?? tasks.length} total</small></div>
            {tasks.slice().sort((a,b)=>b.documents.length-a.documents.length).slice(0,5).map(t=>
              <button key={t.id} disabled={locks} className={styles.row} onClick={()=>inspect(t)}><div>{t.title}
                <small>{openQuestion(t)?"In senior inbox":names[t.category]||"Review"} · {t.documents.length} affected</small></div><ArrowRight size={16}/></button>)}
            {!tasks.length&&<p>No unresolved document checks reported. Review the reconciliation and setup status separately.</p>}
            {tasks.length>5&&<button onClick={()=>select("professional")} disabled={locks}>All decisions</button>}
          </div>
          <div className={styles.box}><h3>Accounting checks</h3>
            <p>{waiting} waiting for supporting documents · {counts.supporting_document||0} evidence only</p>
            {!!counts.unprepared&&<button disabled={locks} onClick={()=>queue("unprepared")}>{counts.unprepared} awaiting preparation</button>}
            <p>{counts.awaiting_purchase||0} awaiting purchase posting · {counts.posting||0} posting</p>
            {analysis?<><p>{matched} of {analysis.settlement_chains?.length||0} invoice chains provisionally matched</p>
              <p>{movements.filter(m=>m.corroborated).length} of {movements.length} bank movements corroborated</p>
              <p>{analysis.summary.conflicts} conflicts · {analysis.summary.missing_support} missing invoice links</p>
              <button onClick={evidence} disabled={locks}>Compare batch evidence <ArrowRight size={15}/></button></>:<p>Batch evidence unavailable or being refreshed.</p>}
            <p>Master discovery · {data.setup.master_discovery?readable(data.setup.master_discovery):"No recorded run"}</p>
            {data.setup.master_setup&&<p>Master setup · {readable(data.setup.master_setup)}</p>}
            {admin&&<button onClick={masters} disabled={locks}>Open company setup</button>}
          </div>
        </div>
      </details>}
      {view==="guided"&&<div className={styles.box}>
        <div className={styles.bar}><b>{inbox?"Senior review inbox":"Guided decisions"}{task?" · "+(index+1)+" of "+guided.length:""}</b>
          {inbox&&<button onClick={()=>select("guided")} disabled={locks}><X size={15}/> Back to decisions</button>}</div>
        {!task&&!inbox&&!!conflicts&&<button onClick={evidence} disabled={locks}>Compare reconciliation conflicts ({conflicts})</button>}
        {!task?<p>{inbox?"No unanswered questions.":open.length?"Remaining questions are in the review inbox.":conflicts?"Check the conflicting sources before confirming any links.":"No current document decisions require your input. Waiting records are tracked in AI Autopilot."}</p>:
        <div className={styles.columns} key={task.version}>
          <div className={styles.question}>
            <small>{names[task.category]||"Review"}</small><h2>{task.title}</h2>
            <p>{task.guidance}</p><p className={styles.reason}>{task.message}</p>
            <div className={styles.buttons}>
              {admin&&["inventory_decision","tally_setup"].includes(task.category)&&<button disabled={locks} className={styles.primary} onClick={masters}>Review company masters</button>}
              {task.category==="bank_reconciliation"&&<Link href="/bank-rec">Open Bank Reconciliation</Link>}
              <button disabled={locks} onClick={()=>openSource(task.documents[0])}>Compare source and entry</button>
            </div>
            {task.thread&&<div className={styles.reason}><b>{task.thread.requested_by} asked</b><p>{task.thread.question}</p>
              {task.thread.answer&&<><b>{task.thread.answered_by} answered</b><p>{task.thread.answer}</p></>}</div>}
            {(!task.thread||admin&&!task.thread.answer)&&<details>
              <summary>{task.thread?"Answer question":"Ask a senior"}</summary>
              <form onSubmit={e=>{e.preventDefault();void submit(task,String(new FormData(e.currentTarget).get("note")||""));}}>
                <textarea required maxLength={800} name="note" aria-label="Review note" placeholder="Describe the decision or evidence needed"/>
                <small>Visible in this workspace. Notes never resolve a check or authorize posting.</small>
                <button disabled={locks}>{task.thread?"Save answer":"Send to review inbox"}</button>
              </form></details>}
          </div>
          <div><h3>Affected documents ({task.documents.length})</h3>
            <div className={styles.files}>{task.documents.map(d=><button key={d.id} className={styles.row} disabled={locks} onClick={()=>openSource(d)}>{d.file}<ArrowRight size={16}/></button>)}</div>
          </div>
        </div>}
        {task&&guided.length>1&&<div className={styles.bar}>
          <button disabled={locks||!index} onClick={()=>inspect(guided[index-1])}>Previous decision</button>
          <button disabled={locks} onClick={()=>inspect(guided[(index+1)%guided.length])}>Next decision <ArrowRight size={15}/></button>
        </div>}
      </div>}
      {view==="professional"&&<details className={styles.box} open={tasks.length>0}>
        <summary>Decision register ({data?.decision_counts?.total ?? tasks.length})</summary>
        <input type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="Search issues and filenames" aria-label="Search decisions"/>
        <div className={styles.register}>
          {choices.map(t=><button className={styles.row} key={t.id} disabled={locks} onClick={()=>inspect(t)}>
            <div><b>{names[t.category]||"Review"} · {t.documents.length} affected</b><small>{t.message}</small></div>
            {openQuestion(t)?"Escalated":t.thread?<CircleCheck size={16}/>:<ArrowRight size={16}/>}</button>)}
          {!choices.length&&<p>No matching decisions.</p>}
        </div>
      </details>}
    </>}
  </section>;
}
