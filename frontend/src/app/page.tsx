import { Pricing } from "./pricing/pricing";
import Link from "next/link";
import { ArrowRight, ArrowUpRight, CirclePlay, Files, BookOpenCheck, ChartColumn, Plus, Check } from "lucide-react";
import { PolicyLinks } from "@/app/policy-links";
import { PublicHeader } from "./public-header";
import { Preview } from "./preview";
import s from "./landing.module.css";

const features = [
  [Files, "Start with the invoice", "Upload the invoice and check the supplier, date and VAT alongside the original document."],
  [BookOpenCheck, "Review each voucher", "Check the ledger allocation, approve the entry and confirm its posting status in Tally."],
  [ChartColumn, "Follow the balance", "Select a company and reporting period to see trading trends and outstanding bills by age."],
] as const;

const questions = [
  ["How do I join my firm?", "Choose Request access on the sign-in page, enter your work email and your firm administrator’s email, then send the draft in your email app. Your administrator arranges access."],
  ["Can I use my existing account?", "Yes. Choose Sign in and use the email and password your firm has set up for you."],
  ["Does uploading an invoice post it to Tally?", "No. Your team can review the extracted details and ledger allocations before approving and posting the voucher."],
  ["Where do the reports get their data?", "The trading dashboard reads from the selected Tally company through the connector. The example above uses sample figures."],
  ["What does Jaxfor Finance cost?", "Start with 25 documents over seven days. Starter costs $2,000 a year and Pro costs $4,500 a year. Additional documents are billed monthly in USD."],
];

function Signup() {
  return <Link className={s.primary} href={process.env.NEXT_PUBLIC_TRIAL_ENABLED === "true" ? "/signup" : "/login?mode=signup"}>{process.env.NEXT_PUBLIC_TRIAL_ENABLED === "true" ? "Start 7-day free trial" : "Get started"} <ArrowRight size={18} /></Link>;
}

export default function Home() {
  return <div className={s.home}>
    <PublicHeader marketing />
    <main>
      <div className={s.glow}>
        <section className={s.hero}>
          <div>
            <p className={s.kicker}>For accounting teams</p>
            <h1>From invoice to <span>Tally.</span></h1>
            <p className={s.description}>Review invoices, approve vouchers and track outstanding balances across your clients in one financial workspace.</p>
            <div className={s.buttons}><Signup /><a href="#demo"><CirclePlay size={20} /> Watch demo</a></div>
            <div className={s.note}><Check size={16} /> Access through your firm administrator</div>
          </div>
          <Preview />
        </section>
      </div>
      <section className={s.section} id="features">
        <p className={s.kicker}>How it works</p>
        <h2>One invoice, from upload to month-end.</h2>
        <div className={s.steps}>
          {features.map(([Icon,title,copy]) => <article key={title}>
            <Icon size={27} aria-hidden /><h3>{title}</h3><p>{copy}</p>
          </article>)}
        </div>
      </section>
      <section className={s.demo} id="demo">
        <video controls playsInline preload="none" poster="/jaxfor-poster.jpg" src="/jaxfor-finance.mp4"
          aria-label="Jaxfor Finance demo with music. A purchase invoice becomes a voucher ready for review." />
        <div><p className={s.kicker}>15-second demo</p>
          <h2>See a voucher take shape.</h2>
          <p>Follow an invoice as Jaxfor Finance picks out the details your accountant needs to check.</p>
          <Signup />
        </div>
      </section>
      <Pricing />
      <section className={s.section} id="faq">
        <p className={s.kicker}>FAQ</p><h2>Before you get started</h2>
        {questions.map(([q,a]) => <details key={q}><summary>{q}<Plus size={18} /></summary><p>{a}</p></details>)}
      </section>
      <section className={s.end}>
        <h2>Bring your team to Jaxfor Finance.</h2>
        <div className={s.buttons}><Signup /><Link href="/pricing">Compare plans <ArrowUpRight size={17} /></Link></div>
      </section>
    </main>
    <footer className={s.footer}>
      <b>Jaxfor Finance</b>
      <Link href="/products/jaxfor-finance" target="_blank" rel="noopener noreferrer">Product ↗</Link>
      <Link href="/pricing">Pricing</Link>
      <a href="#faq">FAQ</a><Link href="/login">Sign in</Link>
    </footer>
    <PolicyLinks />
  </div>;
}
