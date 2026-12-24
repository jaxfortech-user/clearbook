"use client";
import { useEffect, useState } from "react";
import { Check, Download, Monitor, ShieldCheck, Wifi, X } from "lucide-react";
import { TallyCompanyConnection } from "./tally-company-connection";
import { api, getClients, type Client } from "@/lib/api";
import styles from "./tally-pairing-wizard.module.css";

const installer = "https://github.com/jaxfortech-user/clearbook/releases/download/connector-latest/JaxforTallySetup.exe";
type Pair = { id: string; code: string; expires_at: string };
type Status = { state: string; online: boolean; tally_alive: boolean; tally_state: string; connector_id: string | null; companies: string[] };

export function TallyPairingWizard({ onConnected, clientId: fixedClientId, connectorId, label = "Connect to Tally" }: { onConnected?: () => void; clientId?: string; connectorId?: string; label?: string }) {
  const [open, setOpen] = useState(false), [step, setStep] = useState(-1);
  const [name, setName] = useState(""), [pair, setPair] = useState<Pair | null>(null);
  const [status, setStatus] = useState<Status | null>(null), [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [clients, setClients] = useState<Client[]>([]), [clientId, setClientId] = useState("");
  const [tallyCompany, setTallyCompany] = useState("");
  useEffect(() => {
    if (open) void getClients().then(setClients).catch(e => setError(e.message));
  }, [open]);
  useEffect(() => {
    if (!open || !pair) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const value = await api.get<Status>(`/api/v1/connector/pairings/${pair.id}`);
        if (!cancelled) {
          setStatus(value);
          if (value.online && value.tally_alive) setStep(current => Math.max(current, 3));
        }
      } catch (e) { if (!cancelled) setError(e instanceof Error ? e.message : "Could not check connection."); }
    };
    void poll();
    const timer = setInterval(poll, 4000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [open, pair]);
  async function generate() {
    setBusy(true); setError("");
    try {
      const value = await api.post<Pair>("/api/v1/connector/pairings", { name: name.trim() });
      setPair(value); setStatus(null); setStep(1);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not create a pairing code."); }
    finally { setBusy(false); }
  }
  async function close() {
    if (pair && status?.state !== "paired") {
      try { await api.delete(`/api/v1/connector/pairings/${pair.id}`); }
      catch { /* A code already redeemed remains managed in Tally PCs. */ }
    }
    setOpen(false); setStep(0); setPair(null); setStatus(null); setError(""); setName("");
    setClientId(fixedClientId || ""); setTallyCompany("");
    onConnected?.();
  }
  async function regenerate() {
    if (pair && status?.state === "waiting") {
      try { await api.delete(`/api/v1/connector/pairings/${pair.id}`); }
      catch (e) { setError(e instanceof Error ? e.message : "Could not revoke the old code."); return; }
    }
    setPair(null); setStatus(null); setStep(0);
  }
  async function connectCompany() {
    if (!pair || !clientId || !tallyCompany) return;
    setBusy(true); setError("");
    try {
      await api.post(`/api/v1/connector/pairings/${pair.id}/company`, { client_id: clientId, tally_company: tallyCompany });
      setStep(4); onConnected?.();
    } catch (e) { setError(e instanceof Error ? e.message : "Company verification failed."); }
    finally { setBusy(false); }
  }
  return <>
    <button className={styles.launch} onClick={() => { setStep(-1); setClientId(fixedClientId || ""); setOpen(true); }}><Monitor size={16}/> {label}</button>
    {open && <div className={styles.overlay} onMouseDown={e => { if (e.target === e.currentTarget) void close(); }}>
      <section className={styles.dialog} role="dialog" aria-modal="true" aria-label="Connect a Tally PC">
        <button className={styles.close} aria-label="Close wizard" onClick={() => void close()}><X size={20}/></button>
        <div className={styles.eyebrow}><ShieldCheck size={16}/> Secure PC setup</div>
        <h2>Connect to Tally</h2>
        {step >= 0 && <div className={styles.steps}>{["Name", "Install", "Pair", "Company"].map((label, i) =>
          <div key={label} className={i <= step ? styles.active : ""}><span>{i < step ? <Check size={13}/> : i+1}</span>{label}</div>)}</div>}
        {step === -1 && <><TallyCompanyConnection clientId={fixedClientId} connectorId={connectorId} onConnected={()=>{setStep(4);onConnected?.();}}/>
          <div style={{borderTop:"1px solid #dbe3f0",marginTop:20,paddingTop:12}}><p>Using a computer that has never been paired?</p>
          <button className={styles.secondary} onClick={()=>setStep(0)}>Add a new PC</button></div></>}
        {step === 0 && <><h3>Name this computer</h3><p>Choose a name your team will recognize, such as Office PC or Laptop.</p>
          <input autoFocus value={name} maxLength={255} onChange={e => setName(e.target.value)} placeholder="e.g. Office PC"/>
          <button className={styles.action} disabled={!name.trim() || busy} onClick={() => void generate()}>Generate pairing code</button></>}
        {step === 1 && <><h3>Install the connector</h3><p>On the Windows PC running Tally, download and run the setup. It opens the pairing window automatically.</p>
          <a className={styles.action} href={installer}><Download size={16}/> Download Windows setup</a>
          <button className={styles.secondary} onClick={() => setStep(2)}>I’ve installed it →</button></>}
        {step === 2 && pair && <><h3>Pair this PC</h3><p>Enter this code in the Jaxfor connector window. It can be used once and expires after 10 minutes.</p>
          <div className={styles.code}>{pair.code}</div>
          <button className={styles.secondary} onClick={() => void navigator.clipboard.writeText(pair.code).catch(() => setError("Copy unavailable. Select the code manually."))}>Copy code</button>
          <p className={styles.status}><Wifi size={15}/> {status?.state === "expired" ? "Code expired" :
            status?.state === "paired" ? (status.tally_state === "no_company" ? "Open a company in Tally." :
              status.tally_state === "tally_unresponsive" ? "Tally is not responding. Check that Tally is responsive." :
              status.online ? "Open Tally and the correct company on this PC." : "Connector offline. Open the Jaxfor Tally Connector on that PC.") :
              "Waiting for the connector…"}</p>
          <p>Keep Tally open with the correct company loaded. The connector checks again automatically.</p>
          <button className={styles.secondary} onClick={() => void regenerate()}>Generate a new code</button></>}
        {step === 3 && <><h3>Connect the company</h3><p>{name} is online. Match the company open in Tally with your shared Jaxfor company.</p>
          <label>Jaxfor company<select disabled={!!fixedClientId} value={clientId} onChange={e => setClientId(e.target.value)}>
            <option value="">Select company</option>{clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
          <label>Open in Tally<select value={tallyCompany} onChange={e => setTallyCompany(e.target.value)}>
            <option value="">Select detected company</option>{status?.companies?.map(c => <option key={c} value={c}>{c}</option>)}</select></label>
          <button className={styles.action} disabled={busy || !clientId || !tallyCompany} onClick={() => void connectCompany()}>
            <ShieldCheck size={16}/> Verify and connect</button>
          {!status?.companies?.length && <p>Open the company in Tally and wait for the next check. Older connectors need the new installer to list companies.</p>}
          <button className={styles.secondary} onClick={() => void close()}>Finish without linking a company</button></>}
        {step === 4 && <><h3>Company connected</h3><p>The Tally company identity has been verified. Review postings in Accounting review.</p>
          <button className={styles.action} onClick={() => void close()}>Done</button></>}
        {error && <p role="alert" className={styles.error}>{error}</p>}
      </section>
    </div>}
  </>;
}
