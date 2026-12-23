import Link from "next/link";
import { Check, Plus } from "lucide-react";
import { PublicHeader } from "../public-header";
import { PolicyLinks } from "../policy-links";
import { Pricing } from "./pricing";
import { Estimate } from "./estimate";
import { plans, number, sales, trialLink, usd } from "./plans";
import s from "./pricing.module.css";

export const metadata = {
  title: "Plans and pricing | Jaxfor Finance",
  description: "Compare annual USD plans for accounting firms, estimate document charges and review trial and renewal terms."
};

const comparison = [
  ["Annual fee (USD)", ...plans.map(p=>p.price?usd(p.price):p.docs?"Free":"Custom")],
  ["Term", "7 days", "12 months", "12 months", "12 months"],
  ["Active clients", ...plans.map(p=>p.clients||"Unlimited")],
  ["Documents per term", ...plans.map(p=>p.docs?number(p.docs):"Unlimited")],
  ["Extra document", ...plans.map(p=>p.rate?usd(p.rate/100):p.docs?"Upgrade required":"Included")],
  ["Extra usage billing", "None", "Monthly", "Monthly", "None"],
  ["Invoice extraction and review", true,true,true,true],
  ["Tally connector", true,true,true,true],
  ["Bank reconciliation", true,true,true,true],
  ["Usage alerts", "80%, 90%, 100%", "80%, 90%, 100%", "80%, 90%, 100%", "No cap"],
  ["USD billing statements", "—",true,true,true],
] as const;

const questions = [
  ["What happens after my seven-day trial?", "Your trial starts when you register and includes one active client, two users and 25 documents. After seven days, your workspace becomes read-only. You can still view existing records and request an upgrade. There is no automatic charge."],
  ["How do you count multipage invoices and retries?", "Upload each invoice as a separate file. A 12-page invoice in one PDF counts as one document. Supporting files and bank statements count separately. Pending uploads reserve capacity. Failed processing releases it, and retries of the same document do not add a second charge. Archiving a processed file does not restore capacity."],
  ["Is the allowance shared across clients?", "Yes. All clients and team members use the same firm-wide allowance. You can use it at any pace during the annual term. A new term starts with a fresh allowance and unused documents do not carry over."],
  ["When are additional documents billed?", "After Starter’s 5,000 or Pro’s 15,000 included documents, each additional processed document costs $0.15 or $0.09 respectively. For example, 200 extra documents cost $30 on Starter or $18 on Pro. Monthly statements close at the end of each calendar month in UTC. Your firm owner can download the CSV from the workspace."],
  ["Can I add more clients than my plan allows?", "The limit applies to active clients. To add another client at the limit, deactivate one you no longer manage or contact us about a larger plan. Extra document fees do not increase the client limit."],
  ["How do upgrades and renewals work?", "Request an upgrade from your workspace or contact sales. We confirm the order with you before activating a paid plan. Paid terms last 12 months and renew manually. Contact us before expiry to arrange the next term. Prices are in USD and exclude applicable taxes."],
];

export default function PricingPage() {
  return <>
    <PublicHeader marketing/>
    <main className={s.page}>
      <Pricing detailed/>
      <div className={s.wrap}>
        <section id="compare" className={s.compare}>
          <p className={s.eyebrow}>Plan comparison</p>
          <h2>Compare limits and features</h2>
          <p className={s.scrollHint}>Swipe across to compare all four plans.</p>
          <div role="region" aria-label="Plan comparison" tabIndex={0} className={s.scroll}>
            <table aria-label="Plan limits and features">
              <thead><tr><th scope="col">Included features</th>{plans.map(p=><th key={p.name} scope="col">{p.name}</th>)}</tr></thead>
              <tbody>{comparison.map(([label,...cells])=><tr key={label}>
                <th scope="row">{label}</th>
                {cells.map((cell,i)=><td key={plans[i].name}>{cell===true?<><Check size={18} aria-hidden/><span className="sr-only">Included</span></>:cell}</td>)}
              </tr>)}</tbody>
            </table>
          </div>
        </section>
        <Estimate/>
        <section id="pricing-faq" className={s.faq}>
          <div><p className={s.eyebrow}>Pricing FAQs</p><h2>Questions about billing</h2>
            <Link href="/terms-of-service" className={s.link}>Read the terms of service</Link></div>
          <div>{questions.map(([question,answer])=><details key={question}>
            <summary>{question}<Plus size={18} aria-hidden/></summary><p>{answer}</p>
          </details>)}</div>
        </section>
      </div>
      <section className={s.end}>
        <h2>Try Jaxfor Finance with one client</h2>
        <p>Seven days and 25 documents. No credit card required.</p>
        <div><Link href={trialLink}>Start free trial</Link><a href={sales("Enterprise")}>Contact sales</a></div>
      </section>
    </main>
    <PolicyLinks/>
  </>;
}
