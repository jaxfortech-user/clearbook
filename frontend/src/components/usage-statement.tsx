export type Bill = {
  period:string; month:string; plan:string; kind:"annual"|"overage";
  quantity:number; unit_cents:number; total_cents:number; status:"issued"|"accruing";
};

export function money(cents:number){
  return (cents/100).toLocaleString("en-US",{currency:"USD",style:"currency"});
}

export function Statements({bills,tenant}:{bills?:Bill[];tenant:string}){
  if(!bills?.length)return null;
  const csv=["Firm,Term start UTC,Month UTC,Plan,Charge,Quantity,Rate USD,Total USD,Status",
    ...bills.map(b=>[tenant,b.period,b.month,b.plan,b.kind,b.quantity,(b.unit_cents/100).toFixed(2),
      (b.total_cents/100).toFixed(2),b.status].join(","))].join("\r\n");
  return <section className="bg-white text-blue-950 border border-slate-200 rounded-xl p-4 min-w-0">
    <div className="flex flex-wrap gap-2 justify-between">
      <h3 className="font-semibold">Billing history · USD</h3>
      <a className="text-blue-700 underline" href={"data:text/csv;charset=utf-8,"+encodeURIComponent(csv)}
        download={"jaxfor-"+tenant+".csv"}>Download CSV</a>
    </div>
    <p className="text-sm text-slate-600 my-2">Extra usage closes at the end of each calendar month (UTC). No automatic payments.</p>
    <div className="max-h-72 overflow-auto">
      {bills.map(b=><div key={b.period+b.month+b.kind} className="flex flex-wrap gap-2 justify-between border-t border-slate-200 py-3 text-sm">
        <div>{b.month} · <span className="capitalize">{b.plan}</span>
          <div>{b.kind==="annual"?"Annual fee":b.quantity+" extra documents × "+money(b.unit_cents)}</div>
        </div>
        <div className="text-right capitalize"><strong>{money(b.total_cents)}</strong><div>{b.status}</div></div>
      </div>)}
    </div>
  </section>;
}
