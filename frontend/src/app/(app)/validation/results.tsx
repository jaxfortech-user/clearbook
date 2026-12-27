"use client"
import {useState} from "react"
import {Original} from "./answers"
import {Action,Answer,Doc,Home,Run,download,human,modes,percent,person,Result} from "./contracts"

function comparison(a:Partial<Answer>,docs:Doc[]){
 return {
  ...a.fields,...a.rows,
  links:a.links?.map(l=>human(l.kind)+" → "+(docs.find(d=>d.hash===l.target)?.name??"Unavailable")+" "+l.locator),
  issues:a.issues?.map(human),
  vouchers:a.vouchers?.map(v=>[v.kind,v.date,v.currency,...v.entries.map(e=>human(e.side)+" "+e.amount+" · "+e.ledger)].join(" · "))
 }
}
function display(v:unknown):string{
 if(v===undefined||v===null||v==="")return "—"
 if(Array.isArray(v))return v.map(display).join("\n")||"—"
 if(typeof v==="object")return Object.entries(v).map(([k,val])=>human(k)+" "+display(val)).join(" · ")
 return String(v)
}
function ResultView({run,home,r,action,busy}:{run:Run,home:Home,r:Result,action:Action,busy:boolean}){
 const [index,choose]=useState((r.discrepancies[0]?.source_index??1)-1)
 const [note,setNote]=useState(""),[assignee,assign]=useState(""),[show,preview]=useState(false)
 const docs=run.groups.find(g=>g.id===r.company)!.documents
 const doc=docs[index],task=run.tasks[doc.id],actual=r.observations[doc.hash]
 const diff=r.discrepancies.find(x=>x.source_index===index+1)
 const expected:Record<string,unknown>=comparison(run.answers[doc.id],docs)
 const observed:Record<string,unknown>=comparison(actual??{},docs)
 const tally=r.assessment==="tally",financial=tally||r.assessment==="accounting"
 const included=(k:string)=>financial?k==="vouchers"||(!tally&&["issues","links"].includes(k)):r.assessment==="current"||!["issues","links","vouchers"].includes(k)
 return <>
 <div className="va-stats">
 <div><small>Evidence available</small><strong>{r.metrics.coverage.correct} / {r.documents}</strong></div>
 <div><small>Exact documents</small><strong>{r.metrics.coverage.correct?r.exact_documents+" / "+r.documents:"Unavailable"}</strong></div>
 <div><small>Decision</small><strong className={r.passed?"va-ok":"va-warn"}>{r.passed?"Passed":r.metrics.coverage.missing?"Incomplete":"Review"}</strong></div></div>
 {r.assessment==="current"&&<p>Stored values can include corrections. Suggested links are recalculated for this selection.</p>}
 {r.assessment==="first_pass"&&<p>Original evidence must match this release. Excluded files cannot establish first-pass accuracy.</p>}
 {tally&&<p>Live read-back of linked postings against approved entries. Unposted vouchers have no live match. This does not audit unrelated entries or closing balances.</p>}
 {Object.entries(r.exclusions).map(([key,n])=><p className="va-warn" key={key}>{human(key)} · {n}</p>)}
 <div className="va-table"><table><thead><tr>{["Measure","Correct","Missing","Extra","Precision","Recall","F1"].map(x=><th key={x}>{x}</th>)}</tr></thead><tbody>
 {Object.entries(r.metrics).map(([k,m])=><tr key={k}><td>{human(k)}</td><td>{m.correct}</td><td>{m.missing}</td><td>{m.extra}</td>
 {[m.precision,m.recall,m.f1].map((x,i)=><td key={i}>{r.metrics.coverage.correct?percent(x):"—"}</td>)}</tr>)}</tbody></table></div>
 <p>Precision measures how many predictions were correct. Recall measures how many required values were found. F1 combines both. A dash means there is no measured ratio.</p>
 {r.confidence.length>0&&<details><summary>Reported confidence vs observed accuracy</summary>{r.confidence.map(b=><p key={b.lower}>{percent(b.average)} average confidence · {percent(b.accuracy)} accurate · {b.observations} predictions</p>)}</details>}
 <h3>Document review</h3>
 <div className="va-row"><select aria-label="Inspect result" value={index} onChange={e=>{choose(+e.target.value);setNote("");assign("")}}>{docs.map((d,i)=><option key={d.id} value={i}>{r.discrepancies.some(x=>x.source_index===i+1)?"Review":"Exact"} · {d.name}</option>)}</select>
 <button onClick={()=>preview(!show)}>{show?"Hide original":"Show original"}</button></div>
 {show&&<Original key={doc.id} doc={doc} run={run}/>}
 {diff&&<p className="va-warn">{diff.errors.map(e=>human(e.metric)+" ("+e.missing+" missing, "+e.extra+" extra)").join(" · ")}</p>}
 {actual?.exclusions.map(x=><p key={x}>{human(x)}</p>)}
 <div className="va-table"><table><thead><tr><th>Check</th><th>Expected</th><th>Observed</th><th>Confidence</th></tr></thead>
 <tbody>{Object.keys(expected).filter(included).map(k=><tr key={k}><td>{human(k)}</td><td>{display(expected[k])}</td><td>{display(observed[k])}</td><td>{percent(actual?.confidence[k]??null)}</td></tr>)}</tbody></table></div>
 {diff&&<><h3>Follow-up</h3><p>{financial?"Check ledger names, entry direction, amounts and posting evidence.":"Compare the original with each flagged field. Check references, amounts and company roles before correcting the source."} A retest creates a separate draft.</p>
 {task&&<p>{task.resolved?"Resolved":"Assigned"} · {person(home,task.assignee)} · {task.note}</p>}
 <div className="va-row"><select aria-label="Senior reviewer" value={assignee} onChange={e=>assign(e.target.value)}><option value="">Choose senior reviewer</option>{home.people.filter(x=>x.admin).map(p=><option value={p.id} key={p.id}>{p.name}</option>)}</select>
 <input placeholder="Investigation or resolution note" maxLength={500} value={note} onChange={e=>setNote(e.target.value)}/>
 <button disabled={busy||!assignee||!note.trim()} onClick={()=>action("assign",{document:doc.id,assignee,note})}>Assign</button>
 {task?.assignee===home.me&&!task.resolved&&<button disabled={busy||!note.trim()} onClick={()=>action("resolve",{document:doc.id,note})}>Resolve</button>}</div></>}
 </>
}

export function Results({run,home,action,busy}:{run:Run,home:Home,action:Action,busy:boolean}){
 const [idx,set]=useState(0)
 const results=run.report!.results
 return <><div className="va-row"><h2>Accuracy report</h2>
 <button onClick={()=>download("validation-"+run.id+".json",run)}>Export private report</button></div>
 <p>Contains company data. Store exports privately.</p>
 <div className="va-grid">{results.map((r,i)=>{const group=run.groups.find(g=>g.id===r.company)!
 return <button className="va-choice" aria-pressed={i===idx} key={i} onClick={()=>set(i)}><b>{group.name}</b>{modes[r.assessment][0]} · {human(group.catalog)}<small>{r.passed?"Passed":r.metrics.coverage.missing?"Incomplete":"Review"} · {r.documents} documents</small></button>})}</div>
 <ResultView key={idx} r={results[idx]} run={run} home={home} action={action} busy={busy}/></>
}
