"use client";

import { useState } from "react";
import { BookOpen, FileText, ListChecks, ChartColumn, Sparkles, CheckCircle2 } from "lucide-react";
import s from "./landing.module.css";

const views = [
  { title: "Review", icon: ListChecks, heading: "Invoice review", status: "Ready for review",
    rows: [["Supplier", "Harbour Supply LLC"], ["Purchase ledger", "Materials"], ["Net amount", "AED 4,000.00"], ["Input VAT", "AED 200.00"]],
    total: ["Invoice total", "AED 4,200.00"] },
  { title: "Voucher", icon: FileText, heading: "Purchase voucher", status: "Posted to Tally",
    rows: [["Supplier", "Harbour Supply LLC"], ["Materials · Dr", "AED 4,000.00"], ["Input VAT · Dr", "AED 200.00"], ["Supplier · Cr", "AED 4,200.00"]],
    total: ["Difference", "AED 0.00"] },
  { title: "Ageing", icon: ChartColumn, heading: "Accounts payable", status: "Outstanding",
    rows: [["Supplier", "Harbour Supply LLC"], ["Invoice date", "08 May 2026"], ["As of", "31 May 2026"], ["Age", "23 days"]],
    total: ["0–30 days", "AED 4,200.00"] },
];

export function Preview() {
  const [index, setIndex] = useState(0);
  const view = views[index];
  return <section className={s.preview} aria-label="Interactive sample">
    <div className={s.bar}><BookOpen size={20} color="#efbd5b" /> Jaxfor Finance <small>Sample workspace</small></div>
    <div className={s.switch}>
      {views.map(({title, icon: Icon}, i) => <button key={title} aria-pressed={index === i} onClick={() => setIndex(i)}>
        <Icon size={16} /> {title}
      </button>)}
    </div>
    <div aria-live="polite" className={s.sheet} key={index}>
      <div><h2>{view.heading}</h2><span><FileText size={14} /> INV-0428</span></div>
      <dl>{[...view.rows, view.total].map(([label, amount]) => <div key={label}><dt>{label}</dt><dd>{amount}</dd></div>)}</dl>
      <strong>{index === 0 ? <Sparkles size={17} /> : <CheckCircle2 size={17} />}{view.status}</strong>
    </div>
  </section>;
}
