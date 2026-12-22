import Link from "next/link";
import { ArrowRight, ArrowUpRight, Files, ChartNoAxesCombined, BookOpenCheck } from "lucide-react";
import { PolicyLinks } from "@/app/policy-links";
import { PublicHeader } from "../../public-header";
import styles from "../../public.module.css";

export const metadata = { title: "Jaxfor Finance | Product, demo and pricing" };
const features = [
  { icon: Files, title: "Capture invoices", copy: "Upload invoices and supporting documents. Check extracted dates, suppliers and VAT against the source." },
  { icon: BookOpenCheck, title: "Review before posting", copy: "Check ledger allocations, approve vouchers and verify the result in Tally." },
  { icon: ChartNoAxesCombined, title: "See what’s outstanding", copy: "Read balances from Tally and explore overdue invoices by client, supplier and age." },
];

export default function FinanceProduct() {
  return <>
    <PublicHeader marketing />
    <main>
      <section className={styles.pitch}>
        <div>
          <h1>A clearer <span>month-end.</span></h1>
          <p>Jaxfor Finance brings invoice review, Tally posting and financial reporting into one workspace for accounting firms.</p>
          <Link href={process.env.NEXT_PUBLIC_TRIAL_ENABLED === "true" ? "/signup" : "/login?mode=signup"} className={styles.cta}>Sign up <ArrowRight size={17} /></Link>
        </div>
        <video controls playsInline preload="none" poster="/jaxfor-poster.jpg" src="/jaxfor-finance.mp4"
          aria-label="Jaxfor Finance demo with music. A purchase invoice becomes a voucher ready for review." />
      </section>
      <section id="features" aria-label="Features" className={styles.features}>
        {features.map(({icon: Icon, title, copy}) => (
          <article key={title}><Icon size={28} aria-hidden /><h2>{title}</h2><p>{copy}</p></article>
        ))}
      </section>
      <section id="pricing" className={styles.pricing}>
        <div><h2>Pricing for your firm</h2><p>Tell us how many clients you manage and how your team uses Tally.</p></div>
        <a className={styles.cta} href="mailto:jaxfortech@gmail.com?subject=Jaxfor%20Finance%20quote%20request">Request a quote <ArrowUpRight size={17} /></a>
      </section>
    </main>
    <PolicyLinks />
  </>;
}
