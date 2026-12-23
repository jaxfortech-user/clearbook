"use client";
import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { usePathname, useRouter } from "next/navigation";

import { useEffect, useRef, useState } from "react";
import { Activity, ArrowDownLeft, ArrowRight, ArrowUpRight, CalendarDays, Landmark, RefreshCw } from "lucide-react";
import { Topbar } from "@/components/layout/topbar";
import { Button } from "@/components/ui/button";
import { api, getClients, type Client } from "@/lib/api";
import finance from "@/components/finance-report.module.css";
import styles from "./trading-dashboard.module.css";

type Side = "sales" | "purchases";
type View = "overview" | Side;
type Filters = { client: string; start: string; end: string };
type Ranked = { name: string; amount: number };
type TradingSide = {
  register: number;
  accounts: number;
  invoice_count: number;
  adjustments: number;
  trend: { month: string; register: number; accounts: number }[];
  parties: Ranked[];
  items: Ranked[];
};
type Source = { source: "tally_live"; client_id: string; from_date: string; to_date: string; tally_company: string; read_at: string };
type ActivityReport = Source & Record<Side, TradingSide> & {
  cash_flow: { in: number; out: number; net: number };
  groups: Record<string, number>;
  unclassified_notes: number;
};
type Position = Source & { balances: Record<string, number>; banks: Ranked[]; stock: number; inventory: Ranked[] };
type Profit = { source: "tally_live"; client_id: string; period: string; gross_profit: number; net_profit: number; total_income: number };
type Reading<T> = { data?: T; error?: string; loading: boolean };

const amountFormat = new Intl.NumberFormat("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const monthFormat = new Intl.DateTimeFormat("en", { month: "short", year: "2-digit", timeZone: "UTC" });
const dateFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const money = (amount: number) => amountFormat.format(Math.abs(amount) < 0.005 ? 0 : amount);
const shortMonth = (month: string) => monthFormat.format(new Date(`${month}-01T00:00:00Z`));
const dateLabel = (date: string) => dateFormat.format(new Date(`${date}T00:00:00Z`));

function defaultPeriod() {
  const now = new Date();
  const month = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  return { start: `${month}-01`, end: `${month}-${String(now.getDate()).padStart(2, "0")}` };
}

function requireLive<T extends { source: string; client_id: string }>(response: T, client: string) {
  if (response.source !== "tally_live" || response.client_id !== client) {
    throw new Error("Tally did not return a verified report for this company.");
  }
  return response;
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Tally data could not be loaded.";
}

function Panel({ title, subtitle, children }: { title: string; subtitle?: string; children: React.ReactNode }) {
  return <section className={styles.panel}>
    <header className={styles.panelHeading}><h2 className={finance.panelTitle}>{title}</h2>{subtitle && <p>{subtitle}</p>}</header>
    {children}
  </section>;
}

function AmountList({ rows, empty = "No entries for this selection." }: { rows: Ranked[]; empty?: string }) {
  if (!rows.length) return <p className={styles.muted}>{empty}</p>;
  return <dl className={styles.amountList}>
    {rows.map(({ name, amount }) => <div key={name}><dt>{name}</dt><dd>{money(amount)}</dd></div>)}
  </dl>;
}

function Headline({ label, amount, icon: Icon }: { label: string; amount?: number; icon: typeof Activity }) {
  return <div className={styles.metric}><dt><Icon size={16} aria-hidden />{label}</dt>
    <dd>{amount === undefined ? "—" : money(amount)}</dd>
  </div>;
}

function Trend({ points, legend }: { points: { month: string; values: number[] }[]; legend: string[] }) {
  const [active, setActive] = useState<string>();
  const chosen = points.find(point => point.month === active) ?? points.at(-1);
  const values = points.flatMap(point => point.values);
  const low = Math.min(0, ...values);
  const high = Math.max(1, ...values);
  const range = high - low;
  const baseline = -low / range * 100;
  return <>
    <div className={styles.chartReadout} aria-live="polite">
      <strong>{chosen && shortMonth(chosen.month)}</strong>
      {legend.map((name, i) => <span key={name}><i className={i ? styles.gold : styles.blue} />{name} <b>{chosen && money(chosen.values[i])}</b></span>)}
    </div>
    <div className={styles.chartScroll}>
      <div className={styles.chart} style={{ gridTemplateColumns: `repeat(${points.length}, minmax(49px, 1fr))` }}>
        {points.map(({ month, values }) => <button key={month} type="button" className={styles.month}
          aria-label={`${shortMonth(month)}. ${legend.map((name, i) => `${name} ${money(values[i])}`).join(", ")}`}
          aria-pressed={chosen?.month === month} onClick={() => setActive(month)}>
          <span className={styles.plot} style={{ "--baseline": `${baseline}%` } as React.CSSProperties}>
            {values.map((value, i) => <span key={legend[i]} className={`${styles.bar} ${i ? styles.gold : styles.blue}`}
              style={{ bottom: `${baseline + Math.min(0, value) / range * 100}%`, height: `${Math.abs(value) / range * 100}%` }} />)}
          </span>
          <span className={styles.monthLabel}>{shortMonth(month)}</span>
        </button>)}
      </div>
    </div>
  </>;
}

function ProfitPanel({ reading, busy, load }: { reading: Reading<Profit>; busy: boolean; load: () => void }) {
  const data = reading.data;
  return <Panel title="Profit and margins" subtitle="Live profit and loss for this period">
    {data ? <>
      <AmountList rows={[{ name: "Gross profit", amount: data.gross_profit }, { name: "Net profit", amount: data.net_profit }]} />
      <dl className={styles.amountList}>
        <div><dt>Gross margin</dt><dd>{data.total_income > 0 ? `${(100 * data.gross_profit / data.total_income).toFixed(1)}%` : "—"}</dd></div>
        <div><dt>Net margin</dt><dd>{data.total_income > 0 ? `${(100 * data.net_profit / data.total_income).toFixed(1)}%` : "—"}</dd></div>
      </dl>
    </> : <>
      {reading.error && <p className={styles.error} role="alert">{reading.error}</p>}
      <Button variant="outline" size="sm" type="button" disabled={busy} onClick={load}>
        {reading.loading ? "Reading Tally…" : "Load profit and margins"}
      </Button>
    </>}
  </Panel>;
}

export default function TradingDashboardPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientsLoading, setClientsLoading] = useState(true);
  const [clientsError, setClientsError] = useState("");
  const [draft, setDraft] = useState<Filters>({ client: "", start: "", end: "" });
  const [applied, setApplied] = useState<Filters>();
  const path = usePathname();
  const router = useRouter();
  const view: View = path.endsWith("/sales-dashboard") ? "sales" : path.endsWith("/purchase-dashboard") ? "purchases" : "overview";
  const [activity, setActivity] = useState<Reading<ActivityReport>>({ loading: false });
  const [position, setPosition] = useState<Reading<Position>>({ loading: false });
  const [profit, setProfit] = useState<Reading<Profit>>({ loading: false });
  const activeRead = useRef<AbortController | null>(null);

  useEffect(() => {
    let active = true;
    getClients().then(rows => {
      if (!active) return;
      setClients(rows);
      const connected = rows.filter(row => row.tally_company);
      setDraft({ client: chosenCompany(connected, connected.length === 1 ? connected[0].id : ""), ...defaultPeriod() });
    }).catch(error => { if (active) setClientsError(errorMessage(error)); })
      .finally(() => { if (active) setClientsLoading(false); });
    return () => { active = false; activeRead.current?.abort(); };
  }, []);

  const refreshing = activity.loading || position.loading || profit.loading;

  async function tallyRead<T>(path: string, setReading: (reading: Reading<T>) => void, validate: (data: T) => T) {
    if (activeRead.current) return;
    const controller = new AbortController();
    activeRead.current = controller;
    setReading({ loading: true });
    try {
      const data = validate(await api.get<T>(path, controller.signal));
      if (!controller.signal.aborted) setReading({ data, loading: false });
    } catch (error) {
      if (!controller.signal.aborted) setReading({ error: errorMessage(error), loading: false });
    } finally {
      activeRead.current = null;
    }
  }

  function updateFilters(next: Filters) {
    setDraft(next);
    setApplied(undefined);
    setActivity({ loading: false });
    setPosition({ loading: false });
    setProfit({ loading: false });
  }

  async function readActivity() {
    if (refreshing || !draft.client || !draft.start || !draft.end || draft.start > draft.end) return;
    const { client, start, end } = draft;
    setApplied(draft);
    setPosition({ loading: false });
    setProfit({ loading: false });
    const period = new URLSearchParams({ client_id: client, from_date: start, to_date: end });
    await tallyRead<ActivityReport>(`/api/v1/reports/trading-dashboard?${period}`, setActivity, response => {
      const data = requireLive(response, client);
      if (data.from_date !== start || data.to_date !== end) throw new Error("Tally returned a different reporting period.");
      return data;
    });
  }

  async function readPosition() {
    if (refreshing || !applied || !activity.data) return;
    const { client, end } = applied;
    const closing = new URLSearchParams({ client_id: client, as_of_date: end });
    await tallyRead<Position>(`/api/v1/reports/trading-dashboard/position?${closing}`, setPosition, response => {
      const data = requireLive(response, client);
      if (data.to_date !== end) throw new Error("Tally returned a different closing date.");
      return data;
    });
  }

  async function readProfit() {
    if (refreshing || !applied || !activity.data) return;
    const { client, start, end } = applied;
    const period = new URLSearchParams({ client_id: client, from_date: start, to_date: end });
    await tallyRead<Profit>(`/api/v1/reports/trading-dashboard/profit?${period}`, setProfit, response => {
      const data = requireLive(response, client);
      if (data.period !== `${start} – ${end}`) throw new Error("Tally returned a different reporting period.");
      return data;
    });
  }

  const trades = activity.data;
  const closing = position.data;
  const company = trades?.tally_company ?? closing?.tally_company;
  const latestRead = [trades?.read_at, closing?.read_at].filter(Boolean).sort().at(-1);
  const selectedClient = clients.find(client => client.id === applied?.client);
  const results = applied && (trades || closing);
  const balance = (name: string) => closing?.balances[name];
  const tabTitle = view === "sales" ? "Sales" : "Purchases";
  const side = view === "overview" ? undefined : trades?.[view];

  return <>
    <Topbar title={view === "overview" ? "Financial Dashboard" : view === "sales" ? "Sales Dashboard" : "Purchase Dashboard"} />
    <main className={`${finance.workspace} ${styles.workspace}`}>
      <div className={styles.toolbar}>
        <nav className={styles.views} aria-label="Trading dashboard views">
          {(["overview", "sales", "purchases"] as const).map(item => <button key={item} type="button"
            aria-pressed={view === item} onClick={() => router.push("/reports/" + ({overview:"trading-dashboard",sales:"sales-dashboard",purchases:"purchase-dashboard"})[item])}>{item[0].toUpperCase() + item.slice(1)}</button>)}
        </nav>
        <form className={styles.filters} onSubmit={event => {
          event.preventDefault();
          void readActivity();
        }}>
          <div className={styles.companyFilter}><label htmlFor="trading-company">Company</label>
            <select id="trading-company" required disabled={refreshing} value={draft.client} onChange={event => updateFilters({ ...draft, client: rememberCompany(event.target.value) })}>
            <option value="" disabled>{clientsLoading ? "Loading companies…" : "Select a company"}</option>
            {clients.map(client => <option key={client.id} value={client.id}>{client.name}</option>)}
            </select>
          </div>
          <label>From<input required disabled={refreshing} type="date" max={draft.end || undefined} value={draft.start} onChange={event => updateFilters({ ...draft, start: event.target.value })} /></label>
          <label>To<input required disabled={refreshing} type="date" min={draft.start || undefined} value={draft.end} onChange={event => updateFilters({ ...draft, end: event.target.value })} /></label>
          <Button type="submit" disabled={!draft.client || refreshing}><RefreshCw size={15} /> Read Tally</Button>
        </form>
      </div>

      {clientsError && <p className={styles.error} role="alert">{clientsError}</p>}
      {!clientsLoading && !clientsError && !clients.length && <p className={styles.status}>Add a client and connect its Tally company to use Trading Dashboards.</p>}
      {!applied && clients.length > 0 && <p className={styles.status}>Choose a company and period, then select Read Tally. Start with one month if Tally has been slow.</p>}
      {applied && <section className={styles.banner} aria-label="Dashboard source and period">
        <div><p className={styles.bannerLabel}><Landmark size={16} aria-hidden />{results ? "Live Tally export" : "Tally company"}</p>
          <h2>{company || selectedClient?.name}</h2>
          <p className={styles.period}><CalendarDays size={15} aria-hidden /> {dateLabel(applied.start)} – {dateLabel(applied.end)}</p>
        </div>
        {latestRead && <div className={styles.sourceStamp}><strong>Read {new Date(latestRead).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</strong><span>Tally base currency</span></div>}
      </section>}
      {refreshing && <p className={styles.status} role="status">{position.loading ? "Reading closing balances from Tally…" : profit.loading ? "Reading profit and loss from Tally…" : "Reading trading activity from Tally…"}</p>}
      {activity.error && <p className={styles.error} role="alert">{activity.error}</p>}
      {position.error && <p className={styles.error} role="alert">{position.error}</p>}

      {results && applied && <>
        {!closing && <div>
          <Button variant="outline" type="button" size="sm" disabled={refreshing} onClick={readPosition}>
            {position.loading ? "Reading closing balances…" : "Read closing balances"}
          </Button>
        </div>}
        <dl className={styles.metrics}>
          {view === "overview" ? <>
            <Headline label="Sales accounts" amount={trades?.sales.accounts} icon={ArrowUpRight} />
            <Headline label="Purchase accounts" amount={trades?.purchases.accounts} icon={ArrowDownLeft} />
            <Headline label="Net cash flow" amount={trades?.cash_flow.net} icon={Activity} />
            <Headline label="Cash and bank at close" amount={closing && ((balance("Bank Accounts") ?? 0) + (balance("Cash-in-Hand") ?? 0))} icon={Landmark} />
          </> : <>
            <Headline label={`${tabTitle} register · incl. VAT`} amount={side?.register} icon={view === "sales" ? ArrowUpRight : ArrowDownLeft} />
            <Headline label={view === "sales" ? "Sales accounts" : "Purchase accounts"} amount={side?.accounts} icon={Activity} />
            <Headline label={view === "sales" ? "Customer ledger balances" : "Supplier ledger balances"} amount={balance(view === "sales" ? "Sundry Debtors" : "Sundry Creditors")} icon={Landmark} />
          </>}
        </dl>

        {view === "overview" ? <div className={styles.panels}>
          {trades && <>
            <Panel title="Sales and purchase trends" subtitle="Monthly movement in Tally account groups">
              <Trend points={trades.sales.trend.map((row, index) => ({ month: row.month, values: [row.accounts, trades.purchases.trend[index].accounts] }))} legend={["Sales accounts", "Purchase accounts"]} />
            </Panel>
            <Panel title="Cash flow" subtitle="Period activity in cash and bank ledgers">
              <AmountList rows={[{ name: "Inflows", amount: trades.cash_flow.in }, { name: "Outflows", amount: trades.cash_flow.out }, { name: "Net cash flow", amount: trades.cash_flow.net }]} />
            </Panel>
          </>}
          {closing && <>
            <Panel title="Receivables and payables" subtitle={`Ledger balances as of ${dateLabel(applied.end)}`}>
              <AmountList rows={[{ name: "Customer balances", amount: closing.balances["Sundry Debtors"] }, { name: "Supplier balances", amount: closing.balances["Sundry Creditors"] }]} />
            </Panel>
            <Panel title="Assets and liabilities" subtitle={`Tally group balances as of ${dateLabel(applied.end)}`}>
              <AmountList rows={[{ name: "Current assets", amount: closing.balances["Current Assets"] }, { name: "Current liabilities", amount: closing.balances["Current Liabilities"] }, { name: "Closing inventory", amount: closing.stock }]} />
            </Panel>
          </>}
          <ProfitPanel reading={profit} busy={refreshing} load={readProfit} />
          {closing && <Panel title="Cash and bank" subtitle={`Closing balances as of ${dateLabel(applied.end)}`}>
            <AmountList rows={[{ name: "Cash in hand", amount: closing.balances["Cash-in-Hand"] }, { name: "Bank accounts", amount: closing.balances["Bank Accounts"] }]} />
            {closing.banks.length > 0 && <details className={styles.details}><summary>Bank ledger balances</summary><AmountList rows={closing.banks} /></details>}
          </Panel>}
        </div> : <div className={styles.panels}>
          {side && trades && <>
            <Panel title={`${tabTitle} trend`} subtitle={`${side.invoice_count} invoices · ${side.adjustments} adjustments in the selected period`}>
              <Trend key={view} points={side.trend.map(row => ({ month: row.month, values: [row.register, row.accounts] }))} legend={["Register · incl. VAT", "Account group"]} />
            </Panel>
            <Panel title="Trading details" subtitle="Register and ledger-group movements for this period">
              <AmountList rows={[
                { name: `${tabTitle} register · incl. VAT`, amount: side.register },
                { name: view === "sales" ? "Sales accounts" : "Purchase accounts", amount: side.accounts },
                ...(view === "sales" ? ["Direct Incomes", "Indirect Incomes"] : ["Direct Expenses", "Indirect Expenses"])
                  .map(name => ({ name, amount: trades.groups[name] })),
              ]} />
              {trades.unclassified_notes > 0 && <p className={styles.muted}>{trades.unclassified_notes} notes could not be assigned to either register from Tally’s ledger groups.</p>}
            </Panel>
            <Panel title={view === "sales" ? "Top customers" : "Top suppliers"} subtitle="By register amount, including VAT"><AmountList rows={side.parties} /></Panel>
            <Panel title="Top stock items" subtitle="By invoiced item value"><AmountList rows={side.items} empty="No item lines were returned on invoices in this period." /></Panel>
          </>}
          {closing && <Panel title="Cash and bank" subtitle={`Closing balances as of ${dateLabel(applied.end)}`}>
            <AmountList rows={[{ name: "Cash in hand", amount: closing.balances["Cash-in-Hand"] }, { name: "Bank accounts", amount: closing.balances["Bank Accounts"] }]} />
          </Panel>}
          {closing && <Panel title="Closing stock" subtitle="Highest-value items in Tally’s stock valuation"><AmountList rows={closing.inventory} /></Panel>}
        </div>}
        <a className={styles.reportLink} href="/reports">Financial reports <ArrowRight size={15} aria-hidden /></a>
      </>}
    </main>
  </>;
}
