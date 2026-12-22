"use client";

import Link from "next/link";
import {useState, useSyncExternalStore} from "react";
import {Captcha} from "@/components/turnstile";
import {api} from "@/lib/api";
import {isSuperAdmin} from "@/lib/auth";

function subscribe(callback:()=>void){
  window.addEventListener("storage",callback);
  return ()=>window.removeEventListener("storage",callback);
}

export default function TurnstilePage(){
  const authorized=useSyncExternalStore(subscribe,isSuperAdmin,()=>false);
  return <main className="min-h-screen bg-slate-100 px-5 py-12 text-blue-950">
    <div className="max-w-lg mx-auto space-y-5">
      <Link href="/admin/tenants" className="underline">CA firms</Link>
      <h1 className="text-2xl font-bold">Cloudflare Turnstile</h1>
      {authorized ? <TurnstileCheck/> : <p>Super administrator access required.</p>}
    </div>
  </main>;
}

function TurnstileCheck(){
  const [token,setToken]=useState("");
  const [active,setActive]=useState(false);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  async function verify(){
    if(!token || busy)return;
    setBusy(true);
    setActive(false);
    setToken("");
    try{
      const result=await api.post<{verified:boolean;hostname:string}>("/api/v1/admin/turnstile",{captcha:token});
      if(result.verified!==true || result.hostname!==window.location.hostname)
        throw new Error("Turnstile did not confirm this hostname.");
      setMessage("Signup challenge verified for "+result.hostname+".");
    }catch(e){setMessage(e instanceof Error?e.message:"Verification failed. Try again.")}
    finally{setBusy(false)}
  }
  return <section className="rounded-xl bg-white p-4 space-y-3 text-sm">
    <h2 className="font-semibold text-base">Signup security</h2>
    <p>Test the signup challenge without sending email or creating a firm.</p>
    {!process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY ? <p>Turnstile site key missing from this build.</p> :
      active ? <><Captcha onToken={setToken}/>
        <button className="rounded-lg bg-blue-700 text-white px-4 py-2 disabled:opacity-50" disabled={!token} onClick={verify}>Verify challenge</button></> :
      <button className="underline text-blue-700" disabled={busy} onClick={()=>{setMessage("");setActive(true)}}>
        {busy?"Verifying…":"Test Turnstile"}
      </button>}
    <p role="status">{message}</p>
  </section>;
}
