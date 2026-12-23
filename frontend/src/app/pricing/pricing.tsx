import Link from "next/link";
import { ArrowRight, ArrowUpRight, Check, Building2, BriefcaseBusiness, Layers, Timer } from "lucide-react";
import { plans, number, sales, trialLink, usd } from "./plans";
import s from "./pricing.module.css";

const icons = [Timer, BriefcaseBusiness, Layers, Building2];

export function Pricing({detailed=false}:{detailed?:boolean}){
  const Heading=detailed?"h1":"h2";
  return <section id="pricing" className={detailed?s.overview:s.compact}>
    <div className={s.wrap}>
      <div className={s.intro}>
        <div>
          <p className={s.eyebrow}>Pricing · USD</p>
          <Heading>{detailed?"Choose a plan for your firm":"Plans at a glance"}</Heading>
          {detailed&&<p>Choose by active client count and total documents across your firm. Paid plans run for 12 months.</p>}
        </div>
        {detailed?<nav aria-label="Pricing sections" className={s.jumps}>
          <a href="#compare">Compare plans</a><a href="#calculator">Cost calculator</a><a href="#pricing-faq">FAQs</a>
        </nav>:<Link className={s.link} href="/pricing">Compare all plans <ArrowRight size={18}/></Link>}
      </div>
      <div className={s.cards}>
        {plans.map((p,i)=>{
          const Icon=icons[i];
          const trial=p.name==="Free trial";
          const features=[
            p.clients ? number(p.clients)+(trial?" active client":" active clients"):"Unlimited clients",
            p.docs ? number(p.docs)+" documents"+(p.price&&detailed?" per year":""):"Unlimited documents",
            p.rate ? usd(p.rate/100)+" per extra document":trial?"No credit card required":"Agreed annual fee"
          ];
          return <article key={p.name} className={p.name==="Pro"?s.featured:undefined}>
            <h3>{detailed&&<Icon size={21} aria-hidden/>}{p.name}</h3>
            {detailed&&<p className={s.description}>{p.intro}</p>}
            <p className={s.price}><strong>{p.price?usd(p.price):trial?"Free":"Custom"}</strong>
              {p.price?" / year":trial?" for 7 days":""}</p>
            <ul>{features.slice(0,detailed?3:2).map(f=><li key={f}><Check size={16} aria-hidden/>{f}</li>)}</ul>
            <Link href={trial?trialLink:sales(p.name)}>{p.action}<ArrowUpRight size={16}/></Link>
          </article>;
        })}
      </div>
      {detailed&&<p className={s.note}>Extra documents are billed monthly in USD. One multipage invoice uploaded as a single file counts once.</p>}
    </div>
  </section>;
}
