"use client";
import { useRef, useEffect, useState } from "react";
import Script from "next/script";

declare global {
  interface Window {
    turnstile?: {render:(target:HTMLElement,opts:{
      sitekey:string; action:string; size:"flexible"; callback:(t:string)=>void;
      "expired-callback":()=>void; "error-callback":()=>boolean; "timeout-callback":()=>void;
    })=>string; remove:(id:string)=>void};
  }
}

export function Captcha({onToken}:{onToken:(token:string)=>void}) {
  const host=useRef<HTMLDivElement>(null);
  const [ready,setReady]=useState(false);
  const [failed,setFailed]=useState(false);
  const [attempt,setAttempt]=useState(0);
  useEffect(()=>{
    if(!ready || !host.current) return;
    const api=window.turnstile;
    let active=true;
    let id:string|undefined;
    function fail(){
      if(active){onToken("");setFailed(true)}
      return true;
    }
    try {
      if(!api) throw new Error("Turnstile unavailable");
      id=api.render(host.current,{
        sitekey:process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY || "",action:"signup",size:"flexible",
        callback:token=>{if(active){setFailed(false);onToken(token)}},
        "expired-callback":()=>{if(active)onToken("")},
        "error-callback":fail,"timeout-callback":fail
      });
    } catch { fail() }
    return ()=>{active=false;if(id)api?.remove(id)};
  },[ready,attempt,onToken]);
  return <><div ref={host} />
    <Script src="https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit"
      onReady={()=>setReady(true)} onError={()=>{onToken("");setFailed(true)}}/>
    {failed && <div role="alert" className="text-sm text-red-700">
      Security check unavailable. <button type="button" className="underline" onClick={()=>{
        if(!window.turnstile){window.location.reload();return}
        onToken("");setFailed(false);setReady(true);setAttempt(n=>n+1);
      }}>Retry security check</button>
    </div>}
  </>;
}
