import Link from "next/link";

type Doc = {id:string;file:string};
type Field = {file:string;field:string;value?:string|null;confidence?:number|null;page?:number|null;text?:string|null};
type Relationship = {documents:Doc[];kind:string;source_locator?:string;status:string;review_status?:string;evidence:Field[]};
type Leg = {source:Doc;target:Doc;amount:string|null;state:string;included:boolean;locator:string;reason?:string|null};
export type Comparisons = {
  settlement_chains?:{invoice:Doc;currency?:string;total:string;remaining:string;legs:Leg[];basis:string;status:string}[];
  bank_movements?:{statement:Doc;locator:string;date?:string;account?:string;currency?:string;reference?:string;
    amount:string;source?:Doc|null;corroborated:boolean;status:string;checks?:string[]}[];
};

export function CompareFields({rows}:{rows:Field[]}) {
  const fields = rows.filter(r=>r.value!=null||r.text);
  if (!fields.length) return null;
  return <details className="my-1 text-sm">
    <summary className="cursor-pointer text-blue-800">Compare source fields ({fields.length})</summary>
    <div className="max-h-72 overflow-auto">
      <table className="w-full text-left text-xs">
        <thead className="sticky top-0 bg-slate-50"><tr>{["Source","Field","Value","Printed evidence","Score"].map(name=><th key={name} className="p-2">{name}</th>)}</tr></thead>
        <tbody>{fields.map((e,i)=><tr className="border-b border-slate-100" key={i}>
          <td className="p-2">{e.file}{e.page?" · p. "+e.page:""}</td>
          <td className="p-2">{e.field.replaceAll("_"," ")}</td><td className="p-2">{e.value??"—"}</td>
          <td className="p-2 break-words">{e.text?<q>{e.text}</q>:"Check original"}</td>
          <td className="p-2">{e.confidence!=null?e.confidence+"/100":"—"}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </details>;
}

function Source({doc}:{doc:Doc}) {
  return <Link className="underline" href={"/documents/"+doc.id}>{doc.file}</Link>;
}

export function BatchComparisons<T extends Relationship>({data,controls}:{
  data:Comparisons & {relationships:T[]};controls:(link:T)=>React.ReactNode
}) {
  const chains=data.settlement_chains||[], bank=data.bank_movements||[];
  const links = new Map(data.relationships.map(l=>[JSON.stringify([l.documents[0]?.id,l.documents[1]?.id,l.source_locator||""]),l]));
  function review(source:Doc,target:Doc,locator:string) {
    const l=links.get(JSON.stringify([source.id,target.id,locator]));
    if (!l) return null;
    return <><CompareFields rows={l.evidence}/>{controls(l)}</>;
  }
  return <div className="my-3 space-y-3 text-sm">
    {!!chains.length&&<details open><summary className="cursor-pointer font-semibold">Invoice settlements ({chains.length})</summary>
      <p>Provisional totals include suggested allocations. Pending links are excluded until reviewed.</p>
      {chains.map(c=><details key={c.invoice.id} className="border-b border-slate-200 py-2">
        <summary className="cursor-pointer">{c.invoice.file} · {c.currency} {c.total} · {c.basis} · {c.status.replaceAll("_"," ")} ·
          {c.remaining.startsWith("-")?" Credit "+c.remaining.slice(1):" Remaining "+c.remaining}
          {c.legs.some(l=>!l.included)?" · Review pending links":""}</summary>
        <Source doc={c.invoice}/>
        {c.legs.map((l,i)=><div className="my-2 rounded bg-slate-50 p-2" key={i}>
          <Source doc={l.source}/> → <Source doc={l.target}/> · {l.amount??"Check amount"} · {l.state} ·
          {l.included?" Counted":" Excluded pending review"}
          {!l.included && l.reason && <p className="text-amber-800">{l.reason}</p>}
          {review(l.source,l.target,l.locator)}
        </div>)}
      </details>)}
    </details>}
    {!!bank.length&&<details open><summary className="cursor-pointer font-semibold">Bank movement review ({bank.length})</summary>
      <p>{bank.filter(b=>b.corroborated).length} corroborated by source records · {bank.filter(b=>b.status==="matched").length} links confirmed. Final matching is in Bank Reconciliation.</p>
      {bank.map(b=><details key={b.statement.id+b.locator} className="border-b border-slate-200 py-2">
        <summary className="cursor-pointer">{b.date} · {b.reference||b.locator} · {b.currency} {b.amount} · {b.source?.file||"Check candidates"} · {b.status}
          {b.corroborated?" · Corroborated":" · Review evidence"}</summary>
        <Source doc={b.statement}/> · {b.account||"Check account"}
        {b.corroborated && <p>Bank, date, currency, reference, direction and amount agree.</p>}
        {!b.corroborated && !!b.checks?.length && <p className="text-amber-800">Check {b.checks.join(", ")}.</p>}
        {b.source?<><Source doc={b.source}/>{review(b.statement,b.source,b.locator)}</>:
          <p>Review missing or competing sources in the findings below.</p>}
      </details>)}
    </details>}
  </div>;
}
