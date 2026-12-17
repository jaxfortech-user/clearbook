"use client";

import type { Reconciliation } from "@/lib/api";
import styles from "./bank-run.module.css";

const money = (value: string | number | undefined) => value == null ? "—" :
  Number(value).toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function BankRun({ rec }: { rec: Reconciliation }) {
  const run = rec.workflow;
  const final = rec.final_brs;
  const queue = rec.transactions.filter(t => !t.matched && t.suggested_voucher && !t.suggested_voucher.verified);
  if (final) {
    const b = final.bridge;
    return <section className={styles.panel} aria-label="Final bank reconciliation statement">
      <header><strong>Bank reconciliation statement</strong>
        <button type="button" onClick={() => window.print()}>Print or save PDF</button>
      </header>
      <div className={styles.body}>
        <strong>{final.company} · {final.account}</strong>
        <p>{final.start} – {final.end} · AED · {final.source}</p>
        <table><thead><tr><th>Opening statement</th><th>Closing statement</th><th>Opening book</th><th>Closing book</th><th>Adjusted book</th><th>Difference</th></tr></thead>
          <tbody><tr>{[final.opening,b.statement_balance,final.book_opening,b.book_balance,b.adjusted_book_balance,b.variance].map((v,i) => <td key={i}>{money(v)}</td>)}</tr></tbody>
        </table>
        <h3>Verified statement lines</h3>
        <table><thead><tr><th>Date</th><th>Reference</th><th>Voucher</th><th>Tally ID</th><th>Movement</th></tr></thead>
          <tbody>{final.lines.map(l => <tr key={l.voucher_id}><td>{l.date}</td><td>{l.reference}</td><td>{l.voucher}</td><td>{l.tally_id}</td><td>{money(l.movement)}</td></tr>)}</tbody>
        </table>
        <h3>Outstanding items</h3>
        {!b.outstanding?.length && <p>None</p>}
        {b.outstanding?.map(item => <p key={item.voucher_id}>{item.date} · {item.reference} · {item.kind.replaceAll("_"," ")} · {money(item.movement)} · {item.reason} · <a href={`/documents/${item.source_document_id}`}>Evidence</a></p>)}
        <p>Approved by {final.approved_by} · {new Date(final.approved_at).toLocaleString()} · Jaxfor Finance</p>
        <small>Statement matching only. Native Tally clearance dates are separate.</small>
      </div>
    </section>;
  }
  if (rec.status !== "in_progress") return null;
  return <section className={styles.panel} aria-label="Reconciliation progress">
    <header><strong>Reconciliation review</strong><span>{rec.summary.matched} of {rec.summary.total} matched</span></header>
    <div className={styles.body}>
      {run?.error ? <p role="alert">{run.error}</p> : run ? <p>Last run · {run.movements} Tally bank movements · AED {money(run.opening)} opening · AED {money(run.closing)} closing</p> : <p>Run auto reconciliation to check live bank entries and supporting documents.</p>}
      {!!run?.issues?.length && <details open><summary>{run.issues.length} Tally checks need attention</summary>{run.issues.map((message,i) => <p key={i}>{message}</p>)}</details>}
      {!!queue.length && <><h3>Voucher review and posting</h3>
        <p>Open each voucher to check the source, approve and post. Verified postings trigger another match check. Run again to see the latest results.</p>
        {queue.map(t => <p key={t.id}><a href={`/vouchers/${t.suggested_voucher_id}`} target="_blank" rel="noopener noreferrer">{t.reference || t.description} · AED {money(t.credit || t.debit)} · {t.suggested_voucher?.status.replaceAll("_"," ")}</a></p>)}
      </>}
      {rec.summary.unmatched > 0 && <p>For missing evidence, <a href="/documents" target="_blank" rel="noopener noreferrer">upload and classify supporting documents</a> for this client, then run again. Check split payments and previous clearances before posting.</p>}
      <p>Sign-off requires verified matches, reviewed outstanding items and a zero difference.</p>
    </div>
  </section>;
}
