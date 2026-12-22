"use client";
import Link from "next/link";
import {useState} from "react";

export default function Demo(){
  const [step,setStep]=useState(0);
  return <main className="min-h-screen bg-slate-100 text-[#18284c] px-5 py-12">
    <div className="mx-auto max-w-4xl space-y-6">
      <Link href="/" className="font-bold text-xl">Jaxfor Finance</Link>
      <div className="p-7 bg-[#18284c] rounded-2xl text-white">
        <p className="text-amber-300 font-semibold">Sample company · Practice only</p>
        <h1 className="mt-2 text-3xl font-bold">Cedar Stationery LLC</h1>
        <p className="mt-3">Try reviewing a supplier bill. This demo uses no credits and sends nothing to Tally.</p>
      </div>
      <div className="grid gap-5 md:grid-cols-2">
        <article className="p-7 bg-white rounded-xl space-y-5">
          <h2 className="font-bold text-xl">Paper Lane · Invoice PL-101</h2>
          <p>10 boxes of office paper at AED 40</p>
          <p>Subtotal AED 400.00</p><p>VAT AED 20.00</p><hr/>
          <p className="font-bold">Total due AED 420.00</p>
        </article>
        <section className="p-7 bg-white rounded-xl space-y-5">
          <h2 className="font-bold text-xl">{["Review the source","Proposed entry","Simulated posting complete"][step]}</h2>
          {step===0?<p>Compare the invoice and proposed voucher before you approve.</p>:
          <><p>Debit · Office supplies AED 400.00</p><p>Debit · Input VAT AED 20.00</p><p>Credit · Paper Lane AED 420.00</p></>}
          <button className="px-4 py-3 rounded-lg bg-blue-700 text-white" onClick={()=>setStep((step+1)%3)}>{["Show proposal","Simulate approval","Start over"][step]}</button>
        </section>
      </div>
      <Link href="/signup" className="underline text-blue-700">Register your firm</Link>
    </div>
  </main>
}