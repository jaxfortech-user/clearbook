"use client";
import { useRef, useEffect } from "react";
import Script from "next/script";

declare global {
  interface Window {
    google?: { accounts: { id: {
      initialize: (o:{client_id:string; callback:(r:{credential:string})=>void})=>void;
      renderButton:(target:HTMLElement, options:Record<string,string>)=>void;
    }}};
  }
}

export function GoogleIdentity({onToken}:{onToken:(token:string)=>void}) {
  const host=useRef<HTMLDivElement>(null);
  const callback=useRef(onToken);
  useEffect(()=>{callback.current=onToken},[onToken]);
  const id=process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID;
  if(!id) return null;
  return <><div ref={host} className="my-3" />
    <Script src="https://accounts.google.com/gsi/client" onReady={()=>{
      if(!window.google || !host.current) return;
      const provider=window.google.accounts.id;
      provider.initialize({client_id:id, callback:r=>callback.current(r.credential)});
      provider.renderButton(host.current,{theme:"outline",size:"large",text:"continue_with"});
    }}/></>;
}
