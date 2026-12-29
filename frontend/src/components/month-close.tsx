"use client";
import {useEffect,useState} from "react";
import Link from "next/link";
import {CircleAlert,CircleCheck,RotateCcw,Square} from "lucide-react";
import {api} from "@/lib/api";
import styles from "./month-close.module.css";

type Line={ledger:string;debit:boolean;amount:string;bill:string};
type Entry={document_id:string;file:string;type:string;date:string;party:string;reference:string;original:string;
  amount:string;vat:string;currency:string;lines:Line[];after?:string[];changed?:boolean;message?:string};
type Exception={document_id:string;file:string;title:string;guidance:string;message:string;party?:string|null;amount?:string|null};
type Run={state:"running"|"needs_attention"|"completed"|"stopped";total:number;posted:number;
  stages:{name:string;total:number;posted:number}[];items:{document_id:string;file:string;reference:string;state:string;message:string}[]};
type Month={months:string[];month:string|null;clean:Entry[];stopped:Entry[];waiting:Entry[];exceptions:Exception[];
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

export function MonthClose({client,admin,revision,available,changed}:{client:string;admin:boolean;revision:string;
  available:(shown:boolean)=>void;changed:()=>void}){
  const [data,setData]=useState<Month>(),[month,setMonth]=useState(""),[tick,setTick]=useState(0);
  const [attested,setAttested]=useState(""),[busy,setBusy]=useState(false);
  const [message,setMessage]=useState(""),[error,setError]=useState(""),[offline,setOffline]=useState("");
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
  if(!data?.month)return offline?<p role="alert" className={styles.alert}>{offline}</p>:null;

  const title=monthName(data.month),run=data.run,running=run?.state==="running";
  const total=data.clean.length+data.stopped.length;
  const problems=(run?.items||[]).filter(i=>["failed","changed","waiting"].includes(i.state));
  const headline=running?`Posting ${title}: ${run.posted} of ${run.total} done`
    :data.preparing?`Preparing ${count(data.preparing,"document")} for ${title}`
    :total?`${title}: ${count(total,"entry","entries")} ready for one approval`
    :data.exceptions.length?`${title}: ${count(data.exceptions.length,"document needs","documents need")} your decision`
    :data.resumable?`${title}: ${count(data.resumable,"entry","entries")} stopped`
    :data.posted?`${title} is posted and verified in Tally`:`${title}: nothing to approve yet`;
  async function act(action:"approve"|"resume"|"stop",body:object={}){
    setBusy(true);setError("");setMessage("");
    try{
      const result=await api.post<{message:string}>(`${path(client)}/${data!.month}/${action}`,body);
      setMessage(result.message);setAttested("");changed();
    }catch(e){setError(failure(e,"That did not work. Try again."));setAttested("");}
    finally{setBusy(false);setTick(n=>n+1);}
  }
  return <section className={styles.month} aria-label="Month approval">
    <header className={styles.head}>
      <div>
        <h2>{headline}</h2>
        <p>{running?"You can close this page. Posting continues and picks up where it left off if Tally goes offline."
          :"Upload everything for the month. Clean entries are summarised below, and only the exceptions need you."}</p>
      </div>
      {data.months.length>1&&<label>Month <select value={data.month} disabled={busy} onChange={e=>{setMonth(e.target.value);setAttested("");setMessage("");setError("");}}>
        {data.months.map(m=><option key={m} value={m}>{monthName(m)}</option>)}</select></label>}
    </header>
    {message&&<p role="status" className={styles.note}>{message}</p>}
    {(error||offline)&&<p role="alert" className={styles.alert}>{error||offline}</p>}

    {run&&run.state!=="stopped"&&(running||problems.length>0)&&<div className={styles.card} aria-label="Posting progress" role="group">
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

    <div className={styles.card}>
      <h3>{data.exceptions.length?<><CircleAlert size={18}/> Needs your decision ({data.exceptions.length})</>:<><CircleCheck size={18}/> No exceptions</>}</h3>
      {data.exceptions.length>0?<ul className={styles.rows}>{data.exceptions.map(e=><li key={e.document_id}>
        <div><strong>{e.title}</strong><small>{[e.file,e.party,e.amount&&money(e.amount)].filter(Boolean).join(" · ")}</small><p>{e.message}</p></div>
        <Link href={`/documents/${e.document_id}`} className={styles.action}>Open<span className={styles.hidden}> {e.file}</span></Link></li>)}</ul>
        :<p>Every entry in this month passed its checks.</p>}
    </div>

    {total>0&&!running&&<div className={styles.card}>
      <h3>Clean entries ({total})</h3>
      <div className={styles.scroll}><table><thead><tr><th>Type</th><th>Entries</th><th>VAT</th><th>Total</th></tr></thead>
        <tbody>{data.summary.groups.map(g=><tr key={g.type}><td>{names[g.type]||g.type}</td><td>{g.count}</td><td>{money(g.vat)}</td><td>{money(g.amount)}</td></tr>)}</tbody></table></div>
      <p>{data.summary.balanced?`Debits and credits agree at ${money(data.summary.debit)}.`:`Debits ${money(data.summary.debit)} and credits ${money(data.summary.credit)} do not agree.`}
        {data.stopped.length>0&&` This includes ${count(data.stopped.length,"entry","entries")} you approved earlier that stopped. This approval resumes ${data.stopped.length===1?"it":"them"}.`}</p>
      <details><summary>Totals by ledger</summary><div className={styles.scroll}><table><thead><tr><th>Ledger</th><th>Debit</th><th>Credit</th></tr></thead>
        <tbody>{data.summary.ledgers.map(l=><tr key={l.ledger}><td>{l.ledger}</td><td>{Number(l.debit)?money(l.debit):"—"}</td><td>{Number(l.credit)?money(l.credit):"—"}</td></tr>)}</tbody></table></div></details>
      <details><summary>Every entry</summary><ul className={styles.rows}>{[...data.clean,...data.stopped].map(e=><li key={e.document_id}>
        <div><Link href={`/documents/${e.document_id}`}>{e.reference||e.file}</Link><small>{e.date} · {names[e.type]||e.type} · {e.party}</small>
          <small>{e.lines.map(l=>`${l.ledger} ${money(l.amount)} ${l.debit?"Dr":"Cr"}`).join(" · ")}</small>
          {!!e.after?.length&&<small>Posts after {e.after.join(", ")}</small>}{e.message&&<small>{e.message}</small>}</div>
        {e.changed&&<span className={styles.tag} data-state="changed">Changed since you approved it</span>}
        <strong>{money(e.amount)}</strong></li>)}</ul></details>
      {admin?<div className={styles.approve}>
        <label><input type="checkbox" checked={attested===data.version} disabled={busy||!data.summary.balanced} onChange={e=>setAttested(e.target.checked?data.version:"")}/>
          I reviewed this summary and the exceptions. Post these entries to Tally.</label>
        <button className={styles.primary} disabled={busy||attested!==data.version} onClick={()=>void act("approve",{reviewed:true,version:data.version})}>
          Approve and post {count(total,"entry","entries")}</button>
        <small>They post in order: purchases, sales, receipts and payments, then credit notes. An entry that changes after this approval is not posted.</small>
      </div>:<p>A CA administrator approves the month.</p>}
    </div>}

    <p className={styles.foot}>{[data.posted&&`${data.posted} posted and verified`,data.waiting.length&&!running&&`${data.waiting.length} approved and waiting`,
      data.supporting&&`${count(data.supporting,"supporting document")} kept as evidence`,data.preparing&&!running&&`${data.preparing} being prepared`].filter(Boolean).join(" · ")}</p>
    {data.later.length>0&&<p className={styles.foot}>Last step: <Link href="/bank-rec">match the bank statement</Link> once the entries above are posted.</p>}
  </section>;
}
