"use client";

import Link from "next/link";
import {useRouter} from "next/navigation";
import { useState, type FormEvent } from "react";
import { BookOpen, CheckCircle2 } from "lucide-react";
import { Captcha } from "@/components/turnstile";
import { GoogleIdentity } from "@/components/google-identity";
import { api, type LoginResponse } from "@/lib/api";
import { setAuthUser, setToken } from "@/lib/auth";

import { PolicyLinks } from "@/app/policy-links";
import { policyVersion } from "@/lib/policies";
import { MobileField } from "./mobile-field";

const terms="/terms-of-service";
const privacy="/privacy-policy";
const enabled=process.env.NEXT_PUBLIC_TRIAL_ENABLED==="true" && process.env.NEXT_PUBLIC_LEGAL_APPROVED_VERSION===policyVersion && process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY;
const input="block w-full mt-1 rounded-lg border border-slate-300 bg-white p-3 text-base font-normal focus:outline-blue-600";

export default function Signup(){
  const router=useRouter();
  const [email,setEmail]=useState("");
  const [google,setGoogle]=useState("");
  const [proof,setProof]=useState("");
  const [ownerName,setOwnerName]=useState("");
  const [captcha,setCaptcha]=useState("");
  const [step,setStep]=useState(1);
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const [attempt,setAttempt]=useState(0);

  async function submit(event:FormEvent<HTMLFormElement>){
    event.preventDefault();
    if(busy)return;
    const data=new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      if(step===1){
        const result=await api.post<{sent:boolean;google_proof?:string;name?:string}>(
          "/api/v1/auth/trial",{email,captcha,google_token:google||null});
        if(!result.sent && !result.google_proof)throw new Error("Could not verify your account.");
        setProof(result.google_proof||"");
        setOwnerName(result.name||"");
        setGoogle("");
        setStep(2);
      } else {
        const response=await api.post<LoginResponse>("/api/v1/auth/trial/verify",{
          ...Object.fromEntries(data),email,google_proof:proof||null,terms_version:policyVersion,accepted:data.has("accepted")
        });
        const {access_token, ...profile}=response;
        setToken(access_token);
        setAuthUser(profile);
        router.replace("/workspace");
      }
    }catch(e){
      setError(e instanceof Error?e.message:"Could not register. Please retry.");
      if(step===1){setCaptcha("");setAttempt(n=>n+1)}
    }finally{setBusy(false)}
  }

  return <><main className="min-h-screen bg-slate-100 p-4 sm:p-10 grid place-items-center text-[#162749]">
    <div className="w-full max-w-5xl rounded-3xl overflow-hidden bg-white shadow-xl grid md:grid-cols-[.85fr_1.25fr]">
      <aside className="bg-[#162749] text-white p-7 sm:p-11">
        <Link href="/" className="flex items-center gap-3 font-bold text-xl"><BookOpen className="text-amber-400"/> Jaxfor Finance</Link>
        <h1 className="mt-9 md:mt-20 text-3xl sm:text-4xl tracking-tight font-semibold leading-tight">Try your first client workflow.</h1>
        <p className="mt-5 text-blue-100">Go from a source invoice to a reviewed Tally entry with your team.</p>
        <ul className="mt-7 space-y-4">
          {["7 days from email verification","25 documents, including multipage invoices","1 client and 2 team members","No credit card required"].map(t=><li key={t} className="flex gap-3"><CheckCircle2 size={20} className="text-amber-400"/>{t}</li>)}
        </ul>
        <Link href="/workspace-demo" className="block mt-9 text-amber-300 underline">Explore a sample company</Link>
      </aside>
      <section className="p-6 sm:p-10">
        <p className="text-xs font-bold uppercase tracking-widest text-blue-700">Step {step} of 2</p>
        <h2 className="font-semibold text-2xl mt-2">{step===1?"Create a firm workspace":proof?"Enter your firm details":"Verify your firm email"}</h2>
        {!enabled ? <p className="my-6">Registration is currently closed. Contact your firm administrator for access.</p> :
        <form className="mt-5 space-y-4 text-sm font-medium" onSubmit={submit}>
          {step===1 ? <>
            <GoogleIdentity onToken={token=>{
              try {
                const raw=token.split(".")[1].replace(/-/g,"+").replace(/_/g,"/");
                setEmail(JSON.parse(atob(raw)).email);setGoogle(token);setError("");
              }catch{setError("Unable to read Google email. Enter your email instead.")}
            }}/>
            <label className="block">Business email<input className={input} required autoComplete="email" type="email" value={email} onChange={e=>{setEmail(e.target.value);setGoogle("")}}/></label>
            <p className="text-slate-600">{google?"Google selected. We’ll email a code only if we need to confirm your address.":"We’ll send a six-digit code to confirm your email."}</p>
            <Captcha key={attempt} onToken={setCaptcha}/>
          </> : <>
            {proof ? <p>Google verified <strong>{email}</strong>. Complete signup within 10 minutes.</p> : <>
            <p>Code sent to <strong>{email}</strong>. It expires in 10 minutes.</p>
            <label className="block">Verification code<input className={input} name="code" autoComplete="one-time-code" inputMode="numeric" pattern="[0-9]{6}" maxLength={6} required/></label>
            </>}
            <button type="button" className="text-blue-700 underline" onClick={()=>{setStep(1);setProof("");setCaptcha("");setError("")}}>{proof?"Change account or restart":"Change email or request another code"}</button>
            <div className="grid gap-4 sm:grid-cols-2">
              <label>Registered firm name<input name="firm" autoComplete="organization" required minLength={2} maxLength={160} className={input}/></label>
              <label>Your full name<input name="name" defaultValue={ownerName} autoComplete="name" required minLength={2} maxLength={120} className={input}/></label>
              <label className="sm:col-span-2">Firm country<input name="country" autoComplete="country-name" minLength={2} maxLength={80} required className={input}/></label>
              <MobileField />
            </div>
            {!proof && <label className="block">Password (12 or more characters)<input name="password" autoComplete="new-password" type="password" minLength={12} maxLength={72} required className={input}/></label>}
            <label className="block"><input type="checkbox" name="accepted" required/> I am at least 18, authorised to register this firm and agree to the <a className="underline" target="_blank" rel="noopener" href={terms}>terms</a>. I have read the <a className="underline" target="_blank" rel="noopener" href={privacy}>privacy policy</a>.</label>
          </>}
          {error && <p role="alert" className="rounded-lg bg-red-50 text-red-800 p-3">{error}</p>}
          <button className="w-full p-3 bg-blue-700 text-white rounded-lg font-bold disabled:opacity-50" disabled={busy || (step===1&&!captcha)}>{busy?"Please wait...":step===1?(google?"Continue with Google":"Send verification code"):"Start 7-day free trial"}</button>
        </form>}
        <p className="mt-5 text-sm">Already registered? <Link className="text-blue-700 underline" href="/login">Sign in</Link></p>
      </section>
    </div>
  </main><PolicyLinks /></>;
}
