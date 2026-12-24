"use client";
import { useEffect, useState } from "react";
import { api, getClients, type Client } from "@/lib/api";
import styles from "./tally-pairing-wizard.module.css";

type Pc = { id:string; name:string; status:string; companies:string[] };
export function TallyCompanyConnection({ clientId, connectorId, onConnected }: {
  clientId?:string; connectorId?:string; onConnected:()=>void;
}) {
  const [pcs,setPcs]=useState<Pc[]>([]),[clients,setClients]=useState<Client[]>([]);
  const [pc,setPc]=useState(connectorId||""),[company,setCompany]=useState(clientId||"");
  const [name,setName]=useState(""),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [loaded,setLoaded]=useState(false);
  const selected=pcs.find(p=>p.id===pc);
  const names=selected?.companies||[];
  useEffect(()=>{
    let cancelled=false;
    async function load(){
      try {
        const [listing,rows]=await Promise.all([api.get<{connectors:Pc[]}>("/api/v1/connector/connectors"),getClients()]);
        if(cancelled)return;
        setPcs(listing.connectors);setClients(rows);setLoaded(true);setError("");
        if(!connectorId)setPc(current=>current||(listing.connectors.length===1?listing.connectors[0].id:""));
      } catch(e){if(!cancelled)setError(e instanceof Error?e.message:"Could not check your PCs.");}
    }
    void load();const timer=setInterval(load,4000);
    return()=>{cancelled=true;clearInterval(timer);};
  },[connectorId]);
  useEffect(()=>{
    const row=clients.find(c=>c.id===company);
    const match=names.find(n=>n.trim().toLowerCase()===row?.name.trim().toLowerCase());
    setName(current=>names.includes(current)?current:match||"");
  },[pcs,pc,company,clients]); // Names are refreshed as companies open in Tally.
  async function connect(){
    setBusy(true);setError("");
    try{await api.post(`/api/v1/connector/connectors/${pc}/company`,{client_id:company,tally_company:name});onConnected();}
    catch(e){setError(e instanceof Error?e.message:"Could not verify this company.");}
    finally{setBusy(false);}
  }
  return <div>
    <h3>Use a PC you already connected</h3>
    <p>Choose the computer running Tally, then select the company open on it. Pairing is only needed when adding a new PC.</p>
    {!loaded&&!error&&<p role="status">Checking your computers…</p>}
    <label>Tally PC<select value={pc} disabled={busy} onChange={e=>{setPc(e.target.value);setName("");}}>
      <option value="">Select your PC</option>{pcs.map(p=><option value={p.id} key={p.id}>{p.name} · {p.status==="connected"?"Online":p.status==="offline"?"Offline":"Open Tally"}</option>)}
    </select></label>
    {selected?.status==="offline"&&<p role="status">Open Jaxfor Tally Connector from the Windows Start menu on {selected.name}. Keep this window open while it reconnects.</p>}
    {selected&&selected.status!=="offline"&&!names.length&&<p role="status">Open Tally and load the company on {selected.name}. The list refreshes automatically. If it stays empty, update the Windows connector.</p>}
    <label>Jaxfor company<select disabled={!!clientId||busy} value={company} onChange={e=>{setCompany(e.target.value);setName("");}}>
      <option value="">Select company</option>{clients.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}
    </select></label>
    <label>Company open in Tally<select disabled={!names.length||busy} value={name} onChange={e=>setName(e.target.value)}>
      <option value="">Select detected company</option>{names.map(n=><option key={n} value={n}>{n}</option>)}
    </select></label>
    <button className={styles.action} disabled={busy||selected?.status!=="connected"||!company||!name} onClick={()=>void connect()}>{busy?"Verifying company…":"Verify and connect"}</button>
    {error&&<p role="alert" className={styles.error}>{error}</p>}
  </div>;
}
