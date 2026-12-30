"use client";
import {useEffect,useRef,useState,type ReactNode} from "react";
import Link from "next/link";
import {ArrowLeft,ArrowRight,Check,CircleAlert,CircleCheck,RotateCcw,Square} from "lucide-react";
import {api} from "@/lib/api";
import {AskCa,DocumentsStep,FieldsForm,SourcePreview,type Ask,type Asked,type Guide} from "./month-steps";
import styles from "./month-close.module.css";

type Place={godown:string;batch:string};
type Decision={kind:"asset";seen:string;lines:string[];capitalize:string[];expense:string[];suggested:string|null}
  |{kind:"return";seen:string;original:string;supplier:boolean;lines:{key:string;name:string;quantity:string;unit:string;places:Place[];chosen:boolean}[]};
type Line={ledger:string;debit:boolean;amount:string;bill:string};
type Entry={number?:string;document_id:string;file:string;type:string;date:string;party:string;reference:string;original:string;
  amount:string;vat:string;currency:string;lines:Line[];after?:string[];changed?:boolean;message?:string};
type Exception={ask?:Ask;asked?:Asked|null;document_id:string;file:string;title:string;guidance:string;message:string;party?:string|null;amount?:string|null;decision?:Decision;
  setup?:{kind:"policy"|"masters";topic:string|null;needs:{type:"account"|"item"|"warehouse";name:string}[]}|null};
type Step={key:string;title:string;hint:string;documents:Exception[];needs:{type:string;name:string;count:number}[]};
type Run={state:"running"|"needs_attention"|"completed"|"stopped";total:number;posted:number;
  stages:{name:string;total:number;posted:number}[];items:{document_id:string;file:string;reference:string;state:string;message:string}[]};
type Month={months:string[];month:string|null;clean:Entry[];stopped:Entry[];waiting:Entry[];exceptions:Exception[];ready?:Asked|null;
  later:{document_id:string;file:string}[];posting:number;posted:number;supporting:number;preparing:number;version:string;resumable:number;
  summary:{groups:{type:string;count:number;amount:string;vat:string}[];ledgers:{ledger:string;debit:string;credit:string}[];
    debit:string;credit:string;balanced:boolean};run:Run|null};

const names:Record<string,string>={Purchase:"Purchases and expenses",Sales:"Sales",Receipt:"Receipts",Payment:"Payments",
  "Credit Note":"Credit notes to customers","Debit Note":"Credit notes from suppliers",Journal:"Journals",Contra:"Bank and cash transfers"};
const states:Record<string,string>={pending:"Next",posting:"Posting",waiting:"Waiting",failed:"Stopped",changed:"Changed"};
const failure=(e:unknown,fallback:string)=>e instanceof Error?e.message:fallback;
const money=(value:string)=>Number(value).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
const count=(n:number,one:string,many=one+"s")=>`${n} ${n===1?one:many}`;
const path=(client:string)=>"/api/v1/accounting-review/"+encodeURIComponent(client)+"/month";
export function monthName(month:string){
  const day=new Date(month+"-01T12:00:00");
  return Number.isNaN(day.valueOf())?month:day.toLocaleDateString(undefined,{month:"long",year:"numeric"});
}

const placeName=(p:Place)=>p.batch==="Primary Batch"?p.godown:`${p.godown}, batch ${p.batch}`;

const kinds:Record<string,[string,string]>={account:["Accounts","an account"],item:["Stock items","a stock item"],warehouse:["Warehouse for","a warehouse"]};

/** Company questions are answered once, however many documents wait for them. */
function setupSteps(exceptions:Exception[]):Step[]{
  const steps=new Map<string,Step>();
  for(const e of exceptions){
    if(!e.setup)continue;
    const policy=e.setup.kind==="policy",key=policy?"policy:"+e.setup.topic:"masters";
    const step=steps.get(key)||{key,title:e.title,hint:e.message,documents:[],needs:[]};
    step.documents.push(e);
    for(const need of e.setup.needs){
      const known=step.needs.find(n=>n.type===need.type&&n.name===need.name);
      if(known)known.count++;else step.needs.push({...need,count:1});
    }
    steps.set(key,step);
  }
  const masters=steps.get("masters");
  if(masters){
    const named=masters.needs.filter(n=>n.name);
    masters.title=named.length===1?`This company needs ${kinds[named[0].type][1]} set up in Tally`:named.length
      ?`This company needs ${named.length} ${named.every(n=>n.type==="account")?"accounts":named.every(n=>n.type==="item")?"stock items":"accounts and stock settings"} set up in Tally`
      :"Match this company's stock items and units with Tally";
    masters.needs=named.sort((a,b)=>b.count-a.count||a.name.localeCompare(b.name));
    masters.hint="Jaxfor suggests the list below from your documents. Check it and approve it once.";
  }
  for(const [key,step] of steps)if(key.startsWith("policy:"))step.hint="Confirm it once in the company accounting policy below.";
  return [...steps.values()].sort((a,b)=>Number(a.key==="masters")-Number(b.key==="masters"));
}

function AssetChoice({decision,busy,save}:{decision:Extract<Decision,{kind:"asset"}>;busy:boolean;save:(body:object)=>void}){
  const [treatment,setTreatment]=useState<"capitalize"|"expense">("capitalize");
  const [ledgers,setLedgers]=useState({capitalize:decision.suggested||"",expense:""});
  const reasons={capitalize:"Used in the business for more than one year",expense:"Small item, charged as an expense under company policy"};
  const [reason,setReason]=useState(""),options=decision[treatment],ledger=ledgers[treatment];
  return <form className={styles.decision} onSubmit={e=>{e.preventDefault();save({seen:decision.seen,treatment,ledger,reason:reason.trim()||reasons[treatment]});}}>
    <p>{decision.lines.join(", ")}</p>
    <fieldset><legend className={styles.hidden}>Treatment</legend>
      <label><input type="radio" name="treatment" checked={treatment==="capitalize"} onChange={()=>setTreatment("capitalize")}/> Asset the business keeps and uses</label>
      <label><input type="radio" name="treatment" checked={treatment==="expense"} onChange={()=>setTreatment("expense")}/> Expense</label></fieldset>
    <label>Tally ledger <select required value={ledger} onChange={e=>setLedgers({...ledgers,[treatment]:e.target.value})}>
      <option value="">Choose a ledger</option>{options.map(o=><option key={o} value={o}>{o}</option>)}</select></label>
    {!options.length&&<p>This company has no {treatment==="capitalize"?"fixed asset":"expense"} ledger yet. Add one under Review Tally masters.</p>}
    <label>Reason <input value={reason} maxLength={1000} placeholder={reasons[treatment]} onChange={e=>setReason(e.target.value)}/></label>
    <button disabled={busy||!ledger}>Save decision</button>
  </form>;
}

function ReturnChoice({decision,busy,save}:{decision:Extract<Decision,{kind:"return"}>;busy:boolean;save:(body:object)=>void}){
  const [moved,setMoved]=useState<boolean|null>(null),[picked,setPicked]=useState<Record<string,string>>({});
  const missing=decision.lines.filter(l=>!l.places.length),open=decision.lines.filter(l=>l.places.length>1);
  const done=moved===false||moved===true&&!missing.length&&open.every(l=>picked[l.key]);
  return <form className={styles.decision} onSubmit={e=>{e.preventDefault();save({seen:decision.seen,moved,places:moved?
      Object.fromEntries(open.map(l=>[l.key,l.places[Number(picked[l.key])]])):{}});}}>
    <p>{decision.lines.map(l=>`${l.quantity} ${l.unit} ${l.name}`).join(", ")} from invoice {decision.original}.</p>
    <fieldset><legend className={styles.hidden}>Goods movement</legend>
      <label><input type="radio" name="moved" checked={moved===true} onChange={()=>setMoved(true)}/> {decision.supplier?"Yes, we sent them back. Reduce stock.":"Yes, we have them back. Add them to stock."}</label>
      <label><input type="radio" name="moved" checked={moved===false} onChange={()=>setMoved(false)}/> No, only the price changed. Leave stock as it is.</label></fieldset>
    {moved&&decision.lines.map(l=>l.places.length===1?<p key={l.key}>{l.name}: {placeName(l.places[0])}</p>:l.places.length?
      <label key={l.key}>{l.name} <select required value={picked[l.key]||""} onChange={e=>setPicked({...picked,[l.key]:e.target.value})}>
        <option value="">Choose the warehouse and batch</option>{l.places.map((p,i)=><option key={i} value={i}>{placeName(p)}</option>)}</select></label>
      :<p key={l.key}>The original invoice does not show where {l.name} is kept. Upload the return note instead.</p>)}
    <button disabled={busy||!done}>Save decision</button>
  </form>;
}

type StepKey="documents"|"setup"|"fix"|"check"|"post"|"bank";
const stepNames:[StepKey,string][]=[["documents","Documents"],["setup","Set up"],["fix","Fix"],["check","Check"],["post","Post"],["bank","Bank"]];
export type MonthTools={upload:()=>void;recheck:()=>void;setup:ReactNode;setupRequest:number};

export function MonthClose({client,admin,revision,tools,available,changed}:{client:string;admin:boolean;revision:string;tools:MonthTools;
  available:(shown:boolean)=>void;changed:()=>void}){
  const [data,setData]=useState<Month>(),[month,setMonth]=useState(""),[tick,setTick]=useState(0);
  const [guide,setGuide]=useState<Guide&{month:string}>(),[guideError,setGuideError]=useState("");
  const [step,setStep]=useState<{month:string;key:StepKey}>(),[current,setCurrent]=useState("");
  const [attested,setAttested]=useState(""),[busy,setBusy]=useState(false);
  const [message,setMessage]=useState(""),[error,setError]=useState(""),[offline,setOffline]=useState("");
  const panel=useRef<HTMLHeadingElement>(null);
  useEffect(()=>{
    let stopped=false,timer:ReturnType<typeof setTimeout>;
    const read=async()=>{
      let wait=15000;
      try{
        const result=await api.get<Month>(path(client)+(month?"?month="+month:""));
        if(stopped)return;
        const shown=!!result?.month&&Array.isArray(result.clean);
        setData(shown?result:undefined);available(shown);setOffline("");
        if(shown&&(result.run?.state==="running"||result.preparing>0||result.posting>0))wait=4000;
      }catch(e){if(!stopped)setOffline(failure(e,"Could not load this month."));}
      if(!stopped)timer=setTimeout(read,wait);
    };
    void read();
    return ()=>{stopped=true;clearTimeout(timer);};
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[client,month,revision,tick]);
  const shownMonth=data?.month||"";
  useEffect(()=>{
    if(!shownMonth)return;
    let stopped=false;
    api.get<Guide>(`${path(client)}/${shownMonth}/documents`).then(r=>{if(!stopped&&Array.isArray(r?.items)){setGuide({...r,month:shownMonth});setGuideError("");}})
      .catch(e=>{if(!stopped)setGuideError(failure(e,"The document check could not load."));});
    return()=>{stopped=true;};
  },[client,shownMonth,revision,tick]);

  const checks=guide?.month===shownMonth?guide:undefined;
  const steps=setupSteps(data?.exceptions||[]),single=(data?.exceptions||[]).filter(e=>!e.setup);
  // A bookkeeper is done with a parked question until the CA replies. The CA still sees it.
  const todo=single.filter(e=>admin||!e.asked||!!e.asked.reply);
  const total=(data?.clean.length||0)+(data?.stopped.length||0),running=data?.run?.state==="running";
  const first:StepKey=!data?"documents":running||data.resumable?"post":!total&&!data.exceptions.length&&data.posted?"bank"
    :checks?.open?"documents":steps.length?"setup":todo.length?"fix":total?"check":"documents";
  // Choose the opening step once per month. After that only the person moves.
  if(shownMonth&&(checks||guideError)&&step?.month!==shownMonth)setStep({month:shownMonth,key:first});
  const {setupRequest}=tools,[handled,setHandled]=useState(setupRequest),[masters,setMasters]=useState(false);
  if(setupRequest!==handled&&shownMonth){setHandled(setupRequest);setMasters(true);setStep({month:shownMonth,key:"setup"});}
  useEffect(()=>{if(setupRequest)panel.current?.scrollIntoView({block:"start"});},[setupRequest]);
  if(!data?.month)return offline?<p role="alert" className={styles.alert}>{offline}</p>:null;

  const active=step?.month===data.month?step.key:first;
  const title=monthName(data.month),run=data.run;
  const held=data.exceptions.length-single.length,parked=single.filter(e=>e.asked&&!e.asked.reply).length;
  const problems=(run?.items||[]).filter(i=>["failed","changed","waiting"].includes(i.state));
  const headline=running?`Posting ${title}: ${run!.posted} of ${run!.total} done`
    :data.preparing?`Preparing ${count(data.preparing,"document")} for ${title}`
    :steps.length?`${title}: ${count(steps.length,"setup step")} to finish${single.length?`, then ${count(single.length,"document")} to check`:""}`
    :single.length&&!total?`${title}: ${count(single.length,"document needs","documents need")} your decision`
    :total&&single.length?`${title}: ${count(total,"entry","entries")} ready, ${count(single.length,"document")} to check`
    :total?`${title}: ${count(total,"entry","entries")} ready for one approval`
    :data.resumable?`${title}: ${count(data.resumable,"entry","entries")} stopped`
    :data.posted?`${title} is posted and verified in Tally`:`${title}: nothing to approve yet`;
  // A tick means nothing is left there, so documents still being read or held keep it open.
  const settled=!data.preparing,clear=settled&&!data.exceptions.length;
  const status:Record<StepKey,[boolean,string]>={
    documents:[checks?.open===0,!checks?"Checking":checks.open?`${checks.open} to answer`:"Answered"],
    setup:[settled&&!steps.length,steps.length?`${steps.length} to do`:settled?"Nothing to do":"Checking"],
    fix:[clear,todo.length?`${todo.length} to answer`:parked?`${parked} with the CA`:held?"After setup":settled?"Nothing to fix":"Checking"],
    check:[clear&&!total&&data.posted>0,total?count(total,"entry","entries"):clear&&data.posted?"Posted":"Nothing yet"],
    post:[clear&&!total&&!running&&!data.resumable&&data.posted>0,running?`${run!.posted} of ${run!.total}`:data.resumable?`${data.resumable} stopped`:data.posted?`${data.posted} posted`:"Not posted"],
    bank:[false,data.later.length?"To match":"Last step"]};
  const index=stepNames.findIndex(([key])=>key===active);
  function go(key:StepKey){
    setStep({month:data!.month!,key});setMessage("");setError("");
    requestAnimationFrame(()=>panel.current?.focus());
  }
  async function send(work:()=>Promise<{message:string}>,fallback:string){
    setBusy(true);setError("");setMessage("");
    try{setMessage((await work()).message);changed();return true;}
    catch(e){setError(failure(e,fallback));return false;}
    finally{setBusy(false);setTick(n=>n+1);}
  }
  const here=`${path(client)}/${data.month}`;
  async function act(action:"approve"|"resume"|"stop",body:object={}){
    await send(()=>api.post(`${here}/${action}`,body),"That did not work. Try again.");setAttested("");
  }
  const decide=(e:Exception,body:object)=>send(()=>api.post(`${path(client)}/decisions/${e.document_id}/${e.decision!.kind}`,body),"The decision was not saved. Try again.");
  const correct=(e:Exception,changes:Record<string,string>)=>send(async()=>{
    const url=`/api/v1/documents/${e.document_id}`,lines=Object.entries(changes).filter(([name])=>name.startsWith("line_items."));
    const fields=Object.fromEntries(Object.entries(changes).filter(([name])=>!name.startsWith("line_items.")));
    const edits:object[]=[...(Object.keys(fields).length?[{fields}]:[]),...lines.map(([name,value])=>{
      const [,line,column]=name.split(".");return {line_edit:{index:Number(line),column,value}};})];
    let seen=e.ask!.seen;
    for(const [n,edit] of edits.entries()){
      // Every save is tied to the version on screen, so a newer reading is never overwritten.
      if(n)seen=(await api.get<{updated_at:string}>(url)).updated_at;
      await api.put(`${url}/corrections`,{...edit,expected_updated_at:seen});
    }
    return {message:"Saved. Jaxfor is checking this document again."};
  },"The correction was not saved. Try again.");
  const confirm=(e:Exception)=>send(async()=>{
    await api.post(`/api/v1/accounting-review/${encodeURIComponent(client)}/source-review/${e.document_id}`,{reviewed:true,fingerprint:e.ask!.fingerprint});
    return {message:"Confirmed. Jaxfor is checking this document again."};
  },"Your confirmation was not saved. Try again.");
  const recheck=()=>send(async()=>{tools.recheck();return {message:"Checking every document again. This can take a minute."};},"Try again.");

  const found=todo.findIndex(e=>e.document_id===current),place=Math.max(0,found),e=todo[place];
  const asset=e?.decision?.kind==="asset";
  const heading:Record<StepKey,string>={documents:`Is ${title} complete?`,setup:steps.length?"Set up this company once":data.preparing?"Checking what this company needs":"This company is set up",
    fix:todo.length?`Question ${place+1} of ${todo.length}`:"Nothing left for you to fix",check:"Do these totals look right?",
    post:running?"Posting to Tally":admin?"Approve once, and Jaxfor posts everything":"Your CA approves and posts",bank:"Match the bank statement"};
  const panelBelow=active==="setup"&&admin&&(steps.length>0||masters);
  const moves=<div className={styles.move}>
        {index>0&&<button onClick={()=>go(stepNames[index-1][0])}><ArrowLeft size={15}/> Back to {stepNames[index-1][1].toLowerCase()}</button>}
        {index<stepNames.length-1&&<button className={active!=="post"&&!(active==="check"&&!admin&&total>0&&!data.ready)?styles.next:undefined} onClick={()=>go(stepNames[index+1][0])}>Next: {stepNames[index+1][1].toLowerCase()} <ArrowRight size={15}/></button>}
      </div>;
  return <><section className={styles.month} aria-label="Month approval">
    <header className={styles.head}>
      <div>
        <h2>{headline}</h2>
        <p>{running?"You can close this page. Posting continues and picks up where it left off if Tally goes offline."
          :"Follow the steps from left to right. Nothing goes to Tally until your CA approves it."}</p>
      </div>
      {data.months.length>1&&<label>Month <select value={data.month} disabled={busy} onChange={x=>{setMonth(x.target.value);setAttested("");setMessage("");setError("");setCurrent("");}}>
        {data.months.map(m=><option key={m} value={m}>{monthName(m)}</option>)}</select></label>}
    </header>
    <nav aria-label="Month steps"><ol className={styles.nav}>{stepNames.map(([key,name],n)=><li key={key}>
      <button aria-current={active===key?"step":undefined} data-done={status[key][0]} onClick={()=>go(key)}>
        <span className={styles.number}>{status[key][0]?<Check size={15} aria-hidden/>:n+1}</span>
        <span><strong>{name}</strong><small>{status[key][1]}</small></span></button></li>)}</ol></nav>
    {message&&<p role="status" className={styles.note}>{message}</p>}
    {(error||offline)&&<p role="alert" className={styles.alert}>{error||offline}</p>}

    <div className={styles.card}>
      <h3 ref={panel} tabIndex={-1}>{heading[active]}</h3>

      {active==="documents"&&<>
        <p>Jaxfor sorted what you uploaded and looked for gaps. It can only see what is here, so some things it has to ask.</p>
        {guideError&&!checks?<p role="alert" className={styles.alert}>{guideError}</p>:
          <DocumentsStep guide={checks} busy={busy} upload={tools.upload}
            answer={(key,value)=>void send(()=>api.post(`${here}/documents/answer`,{key,value}),"Your answer was not saved. Try again.")}/>}
      </>}

      {active==="setup"&&<>
        {steps.length?<><p>{count(held,"document is","documents are")} waiting for {steps.length===1?"this step":"these steps"}. Jaxfor checks {held===1?"it":"them"} again after you approve.</p>
          <ol className={styles.steps}>{steps.map(s=><li key={s.key}>
            <div><strong>{s.title}</strong><p>{s.hint}</p>
              {["account","item","warehouse"].map(type=>[type,s.needs.filter(n=>n.type===type)] as const).filter(([,list])=>list.length).map(([type,list])=>
                <div key={type} className={styles.needs}><span>{kinds[type][0]}</span><ul>{list.map(n=><li key={n.name}>{n.name} <small>{count(n.count,"document")}</small></li>)}</ul></div>)}
              <details><summary>Show {count(s.documents.length,"document")}</summary><ul className={styles.files}>{s.documents.map(d=><li key={d.document_id}>
                <Link href={`/documents/${d.document_id}`}>{d.file}</Link></li>)}</ul></details></div>
          </li>)}</ol>
          {!admin&&<p>A CA administrator completes company setup. You can carry on with the next step.</p>}</>
        :<><p>{data.preparing?"Jaxfor is still checking some documents. Anything this company needs appears here.":"No document is waiting for a missing account, stock item or company setting."}</p>
          {admin&&!masters&&<button onClick={()=>setMasters(true)}>Review Tally masters anyway</button>}</>}
      </>}

      {active==="fix"&&(e?<div className={styles.fix}>
        <div className={styles.question}>
          <small>{[e.file,e.party,e.amount&&money(e.amount)].filter(Boolean).join(" · ")}</small>
          <h4>{asset?"Does the business keep this item, or use it up?":e.ask?.title||e.title}</h4>
          <p>{asset?"Something used for more than a year is usually an asset. Its cost is spread over the time you use it.":e.ask?.why||e.message}</p>
          {e.decision&&admin?e.decision.kind==="asset"?<AssetChoice key={e.document_id+e.decision.seen} decision={e.decision} busy={busy} save={b=>void decide(e,b)}/>
            :<ReturnChoice key={e.document_id+e.decision.seen} decision={e.decision} busy={busy} save={b=>void decide(e,b)}/>
          :e.decision?<p>A CA administrator answers this. Send a note below if you know the answer.</p>
          :e.ask&&(e.ask.fields.length>0||e.ask.confirm)&&<FieldsForm key={e.document_id+e.ask.fingerprint} ask={e.ask} busy={busy}
              save={c=>void correct(e,c)} confirm={()=>void confirm(e)}/>}
          <AskCa key={"ask-"+e.document_id} asked={e.asked} admin={admin} busy={busy}
            send={(text,reply)=>send(()=>api.post(`${here}/questions/${e.document_id}${reply?"/reply":""}`,{text}),"Your note was not sent. Try again.")}/>
          <div className={styles.buttons}>
            {todo.length>1&&<><button disabled={busy} onClick={()=>setCurrent(todo[(place+todo.length-1)%todo.length].document_id)}><ArrowLeft size={15}/> Previous</button>
              <button disabled={busy} onClick={()=>setCurrent(todo[(place+1)%todo.length].document_id)}>Skip for now <ArrowRight size={15}/></button></>}
            <button disabled={busy} onClick={()=>void recheck()}>I fixed it, check again</button>
          </div>
          {!!(e.ask?.title||e.decision)&&e.message&&<details><summary>What Jaxfor checked</summary><p>{e.message}</p></details>}
        </div>
        <SourcePreview key={e.document_id} id={e.document_id} file={e.file}/>
      </div>:<p>{single.length?`${count(single.length,"question is","questions are")} with the CA. You can check the totals while you wait.`
        :data.preparing?"Jaxfor is still checking some documents. New questions appear here."
        :held?"Finish the company setup first. New questions can appear after that.":"Every document that Jaxfor could prepare has passed its checks."}</p>)}
      {active==="fix"&&single.length>0&&<details><summary>All documents with a question ({single.length})</summary><ul className={styles.rows}>{single.map(d=><li key={d.document_id}>
        <div><Link href={`/documents/${d.document_id}`}>{d.file}</Link><small>{d.ask?.title||d.title}</small></div>
        {d.asked&&<span className={styles.tag} data-state={d.asked.reply?"":"changed"}>{d.asked.reply?"CA replied":"With the CA"}</span>}
        {todo.includes(d)&&<button onClick={()=>setCurrent(d.document_id)}>Show<span className={styles.hidden}> {d.file}</span></button>}</li>)}</ul></details>}

      {active==="check"&&<>
        {(held>0||single.length>0||!!checks?.open||data.preparing>0)&&<ul className={styles.open} aria-label="Still open">
          {data.preparing>0&&<li>{count(data.preparing,"document is","documents are")} still being prepared.</li>}
          {!!checks?.open&&<li>{count(checks.open,"document check is","document checks are")} not answered. <button onClick={()=>go("documents")}>Answer</button></li>}
          {held>0&&<li>{count(held,"document waits","documents wait")} for company setup. <button onClick={()=>go("setup")}>Set up</button></li>}
          {single.length>0&&<li>{count(single.length,"document has","documents have")} a question. <button onClick={()=>go("fix")}>Fix</button></li>}
          {(held>0||single.length>0||data.preparing>0)&&<li>Those documents are not in the totals below and will not be posted yet.</li>}</ul>}
        {total>0?<>
          <div className={styles.scroll}><table><thead><tr><th>Type</th><th>Entries</th><th>VAT</th><th>Total</th></tr></thead>
            <tbody>{data.summary.groups.map(g=><tr key={g.type}><td>{names[g.type]||g.type}</td><td>{g.count}</td><td>{money(g.vat)}</td><td>{money(g.amount)}</td></tr>)}</tbody></table></div>
          <p>{data.summary.balanced?`Debits and credits agree at ${money(data.summary.debit)}.`:`Debits ${money(data.summary.debit)} and credits ${money(data.summary.credit)} do not agree.`}
            {data.stopped.length>0&&` This includes ${count(data.stopped.length,"entry","entries")} you approved earlier that stopped. This approval resumes ${data.stopped.length===1?"it":"them"}.`}</p>
          <details><summary>Totals by ledger</summary><div className={styles.scroll}><table><thead><tr><th>Ledger</th><th>Debit</th><th>Credit</th></tr></thead>
            <tbody>{data.summary.ledgers.map(l=><tr key={l.ledger}><td>{l.ledger}</td><td>{Number(l.debit)?money(l.debit):"—"}</td><td>{Number(l.credit)?money(l.credit):"—"}</td></tr>)}</tbody></table></div></details>
          <details><summary>Every entry</summary><ul className={styles.rows}>{[...data.clean,...data.stopped].map(x=><li key={x.document_id}>
            <div><Link href={`/documents/${x.document_id}`}>{x.number||x.reference||x.file}</Link><small>{x.date} · {names[x.type]||x.type} · {x.party}</small>
              <small>{x.lines.map(l=>`${l.ledger} ${money(l.amount)} ${l.debit?"Dr":"Cr"}`).join(" · ")}</small>
              {!!x.after?.length&&<small>Posts after {x.after.join(", ")}</small>}{x.message&&<small>{x.message}</small>}</div>
            {x.changed&&<span className={styles.tag} data-state="changed">Changed since you approved it</span>}
            <strong>{money(x.amount)}</strong></li>)}</ul></details>
        </>:<p>{data.posted?"Every prepared entry is already in Tally.":"There are no entries to check yet."}</p>}
        {!admin&&total>0&&(data.ready?<div className={styles.buttons}><p>You told the CA that this month is ready.</p>
            <button disabled={busy} onClick={()=>void send(()=>api.post(`${here}/hand-over`,{done:false}),"Try again.")}>Take it back</button></div>
          :<button className={styles.primary} disabled={busy} onClick={()=>void send(()=>api.post(`${here}/hand-over`,{done:true}),"Your CA was not told. Try again.")}>Tell the CA this month is ready</button>)}
      </>}

      {active==="post"&&<>
        {run&&run.state!=="stopped"&&(running||problems.length>0)&&<div className={styles.progress} aria-label="Posting progress" role="group">
          <progress max={run.total} value={run.posted} aria-label="Entries posted"/>
          <ol className={styles.stages}>{run.stages.map(s=><li key={s.name} data-done={s.posted===s.total}>
            <span>{s.name}</span><strong>{s.posted} of {s.total}</strong></li>)}</ol>
          {problems.length>0&&<ul className={styles.rows}>{problems.map(i=><li key={i.document_id}>
            <div><Link href={`/documents/${i.document_id}`}>{i.reference||i.file}</Link><small>{i.message}</small></div>
            <span className={styles.tag} data-state={i.state}>{states[i.state]||i.state}</span></li>)}</ul>}
          {admin&&running&&<button disabled={busy} onClick={()=>void act("stop")}><Square size={14}/> Stop after the current entry</button>}
        </div>}
        {admin&&!running&&data.resumable>(data.clean.length?data.stopped.length:0)&&<div className={styles.resume}>
          <p>{count(data.resumable,"approved entry","approved entries")} stopped before finishing. Jaxfor checks Tally first, so nothing is posted twice.</p>
          <button className={styles.primary} disabled={busy} onClick={()=>void act("resume")}><RotateCcw size={15}/> Resume all</button>
        </div>}
        {data.ready&&total>0&&!running&&<p className={styles.note}>{data.ready.by} marked this month ready for approval.</p>}
        {total>0&&!running?admin?<div className={styles.approve}>
          {(data.exceptions.length>0||!!checks?.open||data.preparing>0)&&<p className={styles.warn}><CircleAlert size={16}/> {[data.exceptions.length&&count(data.exceptions.length,"document is held","documents are held"),
            checks?.open&&count(checks.open,"document check is","document checks are")+" not answered",data.preparing&&`${data.preparing} being prepared`].filter(Boolean).join(", ")}. You can post the rest now and approve again later.</p>}
          <label><input type="checkbox" checked={attested===data.version} disabled={busy||!data.summary.balanced} onChange={x=>setAttested(x.target.checked?data.version:"")}/>
            I reviewed the totals and the open questions. Post these entries to Tally.</label>
          <button className={styles.primary} disabled={busy||attested!==data.version} onClick={()=>void act("approve",{reviewed:true,version:data.version})}>
            Approve and post {count(total,"entry","entries")}</button>
          <small>They post in order: purchases, sales, receipts and payments, then credit notes. An entry that changes after this approval is not posted.</small>
        </div>:<p>{count(total,"entry is","entries are")} ready. A CA administrator approves the month.</p>
        :!running&&!problems.length&&<p>{data.posted?<><CircleCheck size={16}/> {count(data.posted,"entry is","entries are")} posted and verified in Tally.</>:"There is nothing to post yet."}</p>}
      </>}

      {active==="bank"&&<>
        <p>This proves that every payment and receipt on the bank statement is in your books, and finds bank fees nobody told you about.</p>
        {(total>0||running||data.exceptions.length>0)&&<p>Post the entries first. Matching works best when everything else is in Tally.</p>}
        <Link className={styles.action} href="/bank-rec">Match the bank statement</Link>
      </>}

      {!panelBelow&&moves}
    </div>

    <p className={styles.foot}>{[data.posted&&`${data.posted} posted and verified`,data.waiting.length&&!running&&`${data.waiting.length} approved and waiting`,
      data.supporting&&`${count(data.supporting,"supporting document")} kept as evidence`,data.preparing&&!running&&`${data.preparing} being prepared`].filter(Boolean).join(" · ")}</p>
  </section>
  {panelBelow&&<><section aria-label="Company setup">{tools.setup}</section><div className={styles.month}>{moves}</div></>}</>;
}
