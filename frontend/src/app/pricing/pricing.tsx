"use client";

import { useState } from "react";
import Link from "next/link";
import { ArrowUpRight, Check } from "lucide-react";
import { contact } from "@/lib/policies";
import { signup } from "../public-header";

const plans = [
  { name:"Free trial", price:0, clients:1, docs:25, rate:0, intro:"Try one client’s workflow.", action:"Start free trial" },
  { name:"Starter", price:2000, clients:5, docs:5000, rate:15, intro:"For a small practice.", action:"Request Starter" },
  { name:"Pro", price:4500, clients:12, docs:15000, rate:9, intro:"For a growing client base.", action:"Request Pro" },
  { name:"Enterprise Solution", price:0, clients:0, docs:0, rate:0, intro:"For larger portfolios.", action:"Contact us" },
];
const number = (n:number) => n.toLocaleString("en-US");
const usd = (n:number) => n.toLocaleString("en-US",{style:"currency",currency:"USD",minimumFractionDigits:0});

function Estimate(){
  const [volume,setVolume]=useState("18000");
  const [clients,setClients]=useState("5");
  const valid = [volume,clients].every(v=>/^[1-9][0-9]{0,7}$/.test(v));
  return <section className="mt-10 rounded-2xl border border-slate-200 bg-white p-6 sm:p-9">
    <h2 className="text-2xl font-bold tracking-tight">Estimate your annual cost</h2>
    <p className="mt-2 text-slate-600">Include documents from all clients. Estimates exclude taxes.</p>
    <div className="mt-6 grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
      {([["Active clients",clients,setClients],["Documents per year",volume,setVolume]] as const).map(([label,value,set],i)=>
        <label key={i} className="text-sm font-semibold">{label}
          <input inputMode="numeric" maxLength={8} value={value} onChange={e=>set(e.target.value)}
            className="mt-2 block w-full rounded-lg border border-slate-300 px-3 py-2 text-lg"/>
        </label>)}
      <div className="contents" aria-live="polite">
        {!valid ? <p className="col-span-full text-red-700">Enter positive whole numbers.</p> : +clients>12 ?
          <a className="underline sm:col-span-2" href={"mailto:"+contact+"?subject=Enterprise%20pricing"}>More than 12 clients? Request an Enterprise quote.</a> :
          plans.slice(1,3).map(p=>{
            const extra=Math.max(0,+volume-p.docs);
            return <div key={p.name} className="border-l-2 border-blue-200 pl-5 text-sm">{p.name}
              {+clients>p.clients?<p className="mt-2 font-semibold">Up to {p.clients} clients</p>:<>
                <strong className="block text-2xl tabular-nums">{usd(p.price+extra*p.rate/100)}</strong>
                <span>{number(extra)} extra · {usd(extra*p.rate/100)}</span></>}
            </div>;
          })}
      </div>
    </div>
  </section>;
}

export function Pricing({detailed=false}:{detailed?:boolean}){
  const Heading=detailed?"h1":"h2";
  return <section id="pricing" className="bg-[#f2f6fc] text-[#17274e] py-16 sm:py-20 px-[5%]">
    <div className="mx-auto max-w-[1200px]">
      <p className="font-bold text-xs tracking-[.18em] text-blue-700">PRICING / USD</p>
      <Heading className="mt-3 text-4xl sm:text-5xl font-bold tracking-tight">Plans for your accounting firm</Heading>
      <p className="mt-4 text-slate-600">Share one annual document allowance across your clients. Pay for additional documents monthly.</p>
      <div className="mt-9 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {plans.map(p=>{
          const pro=p.name==="Pro";
          const features=[
            p.clients ? number(p.clients)+(p.clients===1?" active client":" active clients"):"Unlimited clients",
            p.docs ? number(p.docs)+" documents"+(p.price?" per year":""):"Unlimited documents",
            p.rate ? usd(p.rate/100)+" per extra document":p.docs?"No card required":"Custom annual agreement"
          ];
          return <article key={p.name} className={"rounded-2xl p-6 border flex flex-col "+(pro?"bg-[#17274e] text-white border-[#17274e] shadow-lg":"bg-white border-slate-200")}>
            <h3 className="text-xl font-bold">{p.name}</h3>
            <p className={"text-sm mt-1 "+(pro?"text-blue-100":"text-slate-600")}>{p.intro}</p>
            <p className="mt-7 mb-6"><strong className="text-3xl font-bold tracking-tight">{p.price?usd(p.price):p.docs?"Free":"Contact us"}</strong>
              <span className="text-sm">{p.price?" / year":p.docs?" for 7 days":""}</span></p>
            <ul className={"border-t pt-5 mb-7 space-y-3 text-sm "+(pro?"border-white/25":"border-slate-200")}>
              {features.map(f=><li key={f} className="flex items-center gap-2"><Check size={16} aria-hidden className={pro?"text-amber-300":"text-blue-700"}/>{f}</li>)}
            </ul>
            <Link className={"mt-auto flex justify-between items-center px-4 py-3 rounded-lg font-semibold text-sm "+(pro?"bg-amber-300 text-blue-950":"bg-blue-50 text-blue-800 hover:bg-blue-100")}
              href={p.name==="Free trial"?signup:"mailto:"+contact+"?subject="+encodeURIComponent("Jaxfor Finance | "+p.name+" enquiry")}>{p.action}<ArrowUpRight size={17}/></Link>
          </article>;
        })}
      </div>
      <p className="mt-5 text-sm text-slate-600">A multipage invoice in one file counts as one document. Failed processing and retries of the same document incur no additional charge.</p>
      {detailed ? <Estimate/> : <Link className="inline-block mt-4 font-semibold text-blue-700 underline" href="/pricing">Estimate your annual cost</Link>}
    </div>
  </section>;
}
