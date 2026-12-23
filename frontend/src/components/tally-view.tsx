"use client";

import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import Link from "next/link";
import { Fragment, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ChevronDown, RefreshCw } from "lucide-react";
import { localToday } from "@/lib/use-tally-report";
import { api, getClients, type Client } from "@/lib/api";
import { Topbar } from "@/components/layout/topbar";
import finance from "./finance-report.module.css";

const views = {
  "day-book": ["Day Book", "Active Tally vouchers and stock notes. Expand a voucher to see both sides of the entry."],
  "stock-summary": ["Stock Summary", "Closing balances from Tally Stock Summary. Opening quantities appear when available."],
  "stock-movement": ["Stock Movement", "Voucher lines with actual and billed quantities as recorded in Tally. Linked notes and invoices can refer to the same goods."],
  "stock-valuation": ["Stock Valuation", "Tally closing values at the selected date. Unit value is closing value divided by quantity. Uses the company’s default valuation."],
  "inventory-analysis": ["Inventory Analysis", "Items ranked by share of closing value, with stock and valuation exceptions."],
  "vat-dashboard": ["VAT Dashboard", "Input and output VAT ledger movements. Other VAT ledgers are listed separately and excluded from the net figure."],
  "vat-reconciliation": ["VAT Reconciliation", "Compare Tally VAT ledger balances with voucher postings. Review VAT 201 separately for tax classifications."],
  "bank-statements": ["Bank Statements", "Tally bank books. Expand a bank to see transactions and running balances. External statements and clearance checks are separate."],
  "invoice-audit": ["Invoice Audit Trail", "Tally invoices and adjustments. Expand to see postings, stock lines and any linked Jaxfor review record."],
  "tally-reconciliation": ["Tally Reconciliation", "Opening balance plus debits less credits compared with the closing ledger balance in Tally."],
  "accounting-exceptions": ["Accounting Exceptions", "Missing balances and differences between Tally ledger movements and posted vouchers. Imbalance metrics cover all ledger masters."],
  "month-end": ["Month-end ledger checks", "Tally ledger balances and posting checks. Checklist decisions are recorded separately in Jaxfor."],
} as const;
type View = keyof typeof views;
type Cell = string | number | null;
type Line = Record<string, Cell>;
type Row = Record<string, Cell | Line[]>;
type Result = {
  client_id: string; from_date: string; to_date: string; view: View; source: string;
  company: string; rows: Row[]; metrics: Record<string, number>;
};

function format(value: Cell | Line[]) {
  if (Array.isArray(value) || value == null || value === "") return "—";
  return typeof value === "number"
    ? value.toLocaleString("en-AE", {minimumFractionDigits: 2, maximumFractionDigits: 4})
    : value;
}

function Lines({rows, caption}: {rows: Row[]; caption: string}) {
  const [expanded, setExpanded] = useState<number | null>(null);
  if (!rows.length) return <p className={finance.notice}>No rows for this selection.</p>;
  const columns = Object.keys(rows[0]).filter(k => !k.startsWith("_"));
  const details = rows.some(r => r._voucher || Array.isArray(r._entries) || Array.isArray(r._items));
  return <div className="table-scroll" tabIndex={0} role="region" aria-label={caption}>
    <table className={finance.table} aria-label={caption}>
      <thead><tr>{details && <th scope="col">Detail</th>}{columns.map(k => <th key={k} scope="col">{k}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => {
        const open = expanded === i;
        return <Fragment key={i}>
          <tr>
            {details && <td><button className={finance.groupToggle} aria-expanded={open}
              aria-label={`Details for ${row.Ledger || row.Party || row["No."] || i + 1}`}
              onClick={() => setExpanded(open ? null : i)}><ChevronDown size={16} style={{transform:open?"rotate(180deg)":"none"}}/>{open?"Hide":"View"}</button></td>}
            {columns.map(k => <td key={k} className={typeof row[k] === "number" ? finance.numeric : undefined}
              style={{whiteSpace:k === "Narration" ? "normal" : "nowrap", minWidth:k === "Narration" ? 200 : undefined,
                color:k === "Status" && row[k] !== "Matched" ? "#a43e12" : undefined}}>{format(row[k])}</td>)}
          </tr>
          {open && <tr className={finance.groupRow}><td colSpan={columns.length+1}>
            <div style={{display:"grid",gap:10,paddingBlock:8,maxWidth:"min(1050px,75vw)"}}>
              {typeof row._voucher === "string" && <Link href={`/vouchers/${row._voucher}`}>Open Jaxfor voucher and review history →</Link>}
              {typeof row._document === "string" && <Link href={`/documents/${row._document}`}>Open original document →</Link>}
              {Array.isArray(row._entries) && <Lines rows={row._entries} caption="Ledger entries"/>}
              {Array.isArray(row._items) && row._items.length > 0 && <Lines rows={row._items} caption="Stock lines"/>}
            </div>
          </td></tr>}
        </Fragment>;
      })}</tbody>
    </table>
  </div>;
}

const subscribe = () => () => {};

export function TallyPanel({view, client, month, onPeriod}: {
  view: View; client?: string; month?: string;
  onPeriod?: (period: {from: string; to: string} | null) => void;
}) {
  const [clients, setClients] = useState<Client[]>([]);
  const [selected, setSelected] = useState("");
  const today = useSyncExternalStore(subscribe, localToday, () => "");
  const [start, setFrom] = useState<string>();
  const [end, setTo] = useState<string>();
  const from = start ?? (month ? month + "-01" : today && today.slice(0, 8) + "01");
  const to = end ?? (month
    ? new Date(Date.UTC(Number(month.slice(0,4)), Number(month.slice(5)), 0)).toISOString().slice(0,10)
    : today);
  const [data, setData] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const pending = useRef<AbortController | null>(null);
  const clientId = client ?? selected;
  const [title, subtitle] = views[view];

  useEffect(() => {
    let alive = true;
    if (client === undefined) getClients().then(items => {
      if (!alive) return;
      setClients(items);
      setSelected(chosenCompany(items, items[0]?.id || ""));
      if (!items.length) setError("Select a configured client before reading Tally.");
    }).catch(e => {if (alive) setError(e.message);});
    return () => { alive = false; pending.current?.abort(); };
  }, [client, month]);

  function clear() { setError(""); setData(null); setSearch(""); setPage(0); }
  async function load() {
    if (!clientId || !from || !to || from > to || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    clear();
    onPeriod?.({from, to});
    setBusy(true);
    try {
      const query = new URLSearchParams({client_id:clientId, from_date:from, to_date:to});
      const result = await api.get<Result>(`/api/v1/reports/views/${view}?${query}`, controller.signal);
      if (result.source !== "tally_live" || result.client_id !== clientId || result.view !== view ||
          result.from_date !== from || result.to_date !== to || !Array.isArray(result.rows))
        throw new Error("Could not confirm the company and reporting period.");
      if (!controller.signal.aborted) setData(result);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Unable to read Tally.");
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  const q = search.trim().toLowerCase();
  const rows = (data?.rows ?? []).filter(row => !q || JSON.stringify(row).toLowerCase().includes(q));
  return <>
    {client !== undefined && <div className={finance.notice}><strong>{title}</strong> · {subtitle}</div>}
    <form className={finance.filters} onSubmit={e=>{e.preventDefault(); void load();}}>
      {client === undefined && <label className={`${finance.field} ${finance.companyField}`}>Client
        <select value={selected} disabled={busy} onChange={e=>{clear();setSelected(rememberCompany(e.target.value));}}>
          {clients.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
      </label>}
      <label className={finance.field}>From<input type="date" required value={from} max={to} disabled={busy || !!month} onChange={e=>{clear();setFrom(e.target.value);onPeriod?.({from:e.target.value, to});}} /></label>
      <label className={finance.field}>To<input type="date" required value={to} min={from} disabled={busy || !!month} onChange={e=>{clear();setTo(e.target.value);onPeriod?.({from, to:e.target.value});}} /></label>
      <button className={finance.action} disabled={busy || !clientId || !from || !to || from>to}><RefreshCw size={14}/>{busy?"Reading Tally…":"Read Tally"}</button>
      {view === "bank-statements" && client === undefined && <Link href="/bank-rec">Reconcile a statement →</Link>}
    </form>
    {error && <div className={finance.error} role="alert">{error}</div>}
    {data && <>
      <div className={finance.notice}>Tally · {data.company} · {from} – {to} · AED
        {["month-end","tally-reconciliation","accounting-exceptions","bank-statements","vat-reconciliation"].includes(view) && " · Debit balances positive, credit balances negative"}
      </div>
      <div style={{display:"flex",flexWrap:"wrap",gap:12}}>
        {Object.entries(data.metrics).map(([label,value])=><div className={finance.metric} key={label}>
          <div className={finance.metricLabel}>{label}</div>
          <div className={finance.metricValue}>{["Items","Rows","Vouchers reviewed","Ledger exceptions"].includes(label)?value:format(value)}</div>
        </div>)}
      </div>
      <section className={finance.panel}>
        <div className={finance.panelHeader} style={{flexWrap:"wrap",gap:8}}>
          <h2 className={finance.panelTitle}>{title} · {rows.length}</h2>
          <input type="search" aria-label="Search report" placeholder="Search report…" value={search}
            onChange={e=>{setSearch(e.target.value);setPage(0);}}/>
        </div>
        <Lines key={page+":"+search} caption={title} rows={rows.slice(page*50,(page+1)*50)}/>
        {rows.length>50 && <div className={finance.panelHeader}>
          <button className={finance.action} disabled={!page} onClick={()=>setPage(page-1)}>Previous</button>
          {page+1} / {Math.ceil(rows.length/50)}
          <button className={finance.action} disabled={(page+1)*50>=rows.length} onClick={()=>setPage(page+1)}>Next</button>
        </div>}
      </section>
    </>}
  </>;
}

export default function TallyView({view}: {view: View}) {
  const [title, subtitle] = views[view];
  return <div className={finance.page}>
    <Topbar title={title} subtitle={subtitle}/>
    <main className={finance.workspace}><TallyPanel view={view}/></main>
  </div>;
}
