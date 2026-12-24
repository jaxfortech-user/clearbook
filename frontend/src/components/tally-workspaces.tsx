"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { TallyPairingWizard } from "./tally-pairing-wizard";

export type TallyWorkspace = { id:string; primary:boolean; connector_id:string|null;
  pc_name:string; tally_company:string|null; verified:boolean; online:boolean };
export const workspacePath=(id:string)=>`/api/v1/clients/${id}/tally-workspaces`;
export function TallyWorkspaces({clientId}:{clientId:string}){
  const [rows,setRows]=useState<TallyWorkspace[]>([]),[error,setError]=useState("");
  async function load(){try{setRows(await api.get<TallyWorkspace[]>(workspacePath(clientId)));setError("");}catch(e){setError(e instanceof Error?e.message:"Could not check Tally.");}}
  useEffect(()=>{setRows([]);void load();const timer=setInterval(load,5000);return()=>clearInterval(timer);},[clientId]); // eslint-disable-line react-hooks/exhaustive-deps
  const primary=rows.find(r=>r.primary);
  return <section className="my-4 rounded-xl border bg-white p-6" aria-label="Company Tally connection">
    <div className="flex flex-wrap items-center justify-between gap-4"><div>
      <h2 className="text-lg font-semibold">Tally connection</h2>
      <p>{!primary?.connector_id?"Choose your PC and the company open in Tally.":!primary.online?`${primary.pc_name} is offline. Open the connector and Tally on that computer.`:!primary.verified?`${primary.pc_name} is online. Select the Tally company to finish setup.`:`Connected to ${primary.tally_company} on ${primary.pc_name}.`}</p>
    </div><TallyPairingWizard clientId={clientId} label={primary?.verified?"Manage connection":"Connect this company"} onConnected={()=>void load()}/></div>
    {rows.length>1&&<ul className="mt-4 space-y-2">{rows.map(row=><li key={row.id}>{row.pc_name} · {row.tally_company||"Choose company"} · {row.online?"Online":"Offline"} · {row.verified?"Verified":"Setup required"}</li>)}</ul>}
    <p className="mt-3 text-sm text-slate-500">Use the same PC for multiple companies. Add another PC through Manage connection when needed. Each destination keeps its own posting history.</p>
    {error&&<p role="alert">{error}</p>}
  </section>;
}
