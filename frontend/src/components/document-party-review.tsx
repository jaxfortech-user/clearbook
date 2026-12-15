"use client";
import { Button } from "@/components/ui/button";
import { useState } from "react";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const labels = { name: "Legal / Tally name", address: "Address", city: "City / emirate", country: "Country", trn: "TRN (15 digits, if registered)", email: "Email", phone: "Phone" };
type Draft = Record<keyof typeof labels, string> & { kind: string; credit_days: number; maintain_billwise: boolean };

export function DocumentPartyReview({ clientId, documentId }: { clientId: string; documentId: string }) {
  const [review, setReview] = useState<{ draft: Draft; source_hash: string; existing_parties: { id: string; name: string }[] } | null>(null);
  const [busy, setBusy] = useState(false), [confirmed, setConfirmed] = useState(false), [error, setError] = useState(""), [saved, setSaved] = useState(false);
  async function request(method: string, body?: unknown) {
    const response = await fetch(`${API}/api/v1/parties/${encodeURIComponent(clientId)}/from-document/${encodeURIComponent(documentId)}`, {
      method, headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}`, "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined,
    });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail));
    return result;
  }
  async function load() {
    setBusy(true); setError(""); setConfirmed(false); setSaved(false);
    try { setReview(await request("GET")); } catch (e) { setError(e instanceof Error ? e.message : "Could not load party details"); } finally { setBusy(false); }
  }
  function update(key: keyof Draft, value: string | number | boolean) {
    if (!review) return;
    setReview({ ...review, draft: { ...review.draft, [key]: value } }); setConfirmed(false);
  }
  const style = { border: "1px solid #d4d4d4", borderRadius: 6, padding: 8, width: "100%" };
  const actionButton = { border: 0, borderRadius: 7, padding: "10px 16px", background: "#4f5ff0", color: "white", fontWeight: 600, cursor: busy ? "wait" : "pointer" };
  return <section style={{ background: "white", border: "1px solid #ddd", borderRadius: 10, padding: 20, marginBottom: 20 }}>
    <h2>Customer / supplier master</h2><p>Review extracted counterparty details and fill missing fields. Saving creates a Jaxfor Finance master; a CA admin then synchronizes and verifies it in Tally.</p>
    <button type="button" disabled={busy} onClick={load} style={{ ...actionButton, opacity: busy ? 0.65 : 1 }}>{busy ? "Loading…" : review ? "Reload from document" : "Review party from this document"}</button>
    {error && <p role="alert" style={{ color: "#b91c1c", whiteSpace: "pre-wrap" }}>{error}</p>}
    {saved ? <p role="status">Party saved with the source document and review history. <a href={`/settings/parties?client_id=${encodeURIComponent(clientId)}`}>Open Customers &amp; Suppliers to synchronize and verify</a>.</p> : review && (review.existing_parties.length > 0 ? <p>This document or party already has a master: {review.existing_parties.map(p => p.name).join(", ")}. <a href={`/settings/parties?client_id=${encodeURIComponent(clientId)}`}>Review the existing master</a>.</p> : <form onSubmit={async e => {
      e.preventDefault(); if (!confirmed) return; setBusy(true); setError("");
      try {
        await request("POST", { expected_source_hash: review.source_hash, reviewed: true, party: { ...review.draft, trn: review.draft.trn || null, email: review.draft.email || null, phone: review.draft.phone || null } });
        setSaved(true); setConfirmed(false);
      } catch (err) { setError(err instanceof Error ? err.message : "Could not create party"); } finally { setBusy(false); }
    }}><fieldset disabled={busy} style={{ border: 0, padding: "16px 0", display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(100%, 220px),1fr))", gap: 12 }}>
      <p style={{ gridColumn: "1 / -1" }}>Party type: <strong>{review.draft.kind}</strong>. Check that this is the customer or supplier, rather than your own client.</p>
      {(Object.keys(labels) as (keyof typeof labels)[]).map(key => <label key={key}>{labels[key]}{key === "address" ? <textarea style={style} required maxLength={2000} value={review.draft[key]} onChange={e => update(key, e.target.value)} /> : <input style={style} required={["name", "city", "country"].includes(key)} maxLength={key === "trn" ? 15 : key === "city" || key === "country" ? 100 : key === "phone" ? 50 : 255} type={key === "email" ? "email" : "text"} value={review.draft[key]} onChange={e => update(key, e.target.value)} />}</label>)}
      <label>Credit period (days)<input style={style} type="number" required min={0} max={3650} value={review.draft.credit_days} onChange={e => update("credit_days", Number(e.target.value))} /></label>
      <label><input type="checkbox" checked={review.draft.maintain_billwise} onChange={e => update("maintain_billwise", e.target.checked)} /> Maintain balances bill by bill</label>
      <label style={{ gridColumn: "1 / -1" }}><input type="checkbox" required checked={confirmed} onChange={e => setConfirmed(e.target.checked)} /> I reviewed these details against the source document.</label>
      <Button className="my-2 h-auto min-h-9 max-w-full whitespace-normal py-2" disabled={!confirmed || busy} type="submit">{busy ? "Saving…" : "Create reviewed party"}</Button>
    </fieldset></form>)}
  </section>;
}
