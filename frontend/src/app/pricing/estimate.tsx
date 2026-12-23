"use client";

import { useState } from "react";
import { number, plans, sales, usd } from "./plans";
import s from "./pricing.module.css";

export function Estimate(){
  const [volume,setVolume]=useState("18000");
  const [clients,setClients]=useState("5");
  const validClients=/^[1-9][0-9]{0,7}$/.test(clients);
  const validVolume=/^(0|[1-9][0-9]{0,7})$/.test(volume);
  const quotes=plans.filter(p=>p.price>0 && p.clients>=Number(clients)).map(p=>{
    const extra=Math.max(0,Number(volume)-p.docs);
    const cost=extra*p.rate;
    return {...p,extra,cost,total:p.price*100+cost};
  });
  const difference=quotes.length===2 ? quotes[0].total-quotes[1].total : 0;
  return <section id="calculator" className={s.calculator} aria-labelledby="estimate-heading">
    <div className={s.inputs}>
      <p className={s.eyebrow}>Cost calculator</p>
      <h2 id="estimate-heading">Estimate your annual cost</h2>
      <p>Enter the most clients you manage at once and the total documents you expect this year.</p>
      <div>
        <label>Active clients<input inputMode="numeric" maxLength={8} value={clients} aria-invalid={!validClients} onChange={e=>setClients(e.target.value)}/></label>
        <label>Documents per year<input inputMode="numeric" maxLength={8} value={volume} aria-invalid={!validVolume} onChange={e=>setVolume(e.target.value)}/></label>
      </div>
      <small>USD estimates exclude taxes. Additional usage is billed monthly after you use the annual allowance.</small>
    </div>
    <div className={s.results} aria-live="polite" aria-atomic="true">
      {!validClients||!validVolume?<p>Enter whole numbers for at least one client and zero or more documents.</p>:
        !quotes.length?<><h3>Enterprise</h3><p>Your firm needs capacity for more than 12 active clients.</p>
          <a className={s.link} href={sales("Enterprise")}>Request an Enterprise quote</a></>:
        <>
          {quotes.map(p=><div className={s.quote} key={p.name}>
            <div><h3>{p.name}</h3><strong>{usd(p.total/100)}</strong></div>
            <div><span>Annual plan</span><span>{usd(p.price)}</span></div>
            <div><span>{number(p.extra)} extra × {usd(p.rate/100)}</span><span>{usd(p.cost/100)}</span></div>
          </div>)}
          <p className={s.verdict}>{quotes.length===1?"Pro covers 6–12 clients. Starter supports up to 5.":
            difference===0?"Both plans have the same estimated cost.":
            (difference>0?"Pro":"Starter")+" saves "+usd(Math.abs(difference)/100)+" per year at this volume."}</p>
        </>}
    </div>
  </section>;
}
