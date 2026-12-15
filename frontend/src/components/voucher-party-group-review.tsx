"use client";
import { useEffect, useState } from "react";
import { getAuthUser } from "@/lib/auth";

export function VoucherPartyGroupReview({ plan, voucherId, disabled, onVerified }: {
  plan: any; voucherId: string; disabled: boolean; onVerified: () => void;
}) {
  const proposal = (plan?.tally_readiness?.issues || []).find((issue: any) => issue.proposed_party_group_fix)?.proposed_party_group_fix;
  const [reviewed, setReviewed] = useState(false), [busy, setBusy] = useState(false);
  const [error, setError] = useState(""), [message, setMessage] = useState("");
  const signature = JSON.stringify([voucherId, proposal]);
  useEffect(() => { setReviewed(false); setError(""); }, [signature]);
  const canReview = ["ca_admin", "super_admin"].includes(getAuthUser()?.role || "");
  if (!proposal) return message ? <p role="status">{message}</p> : null;
  return <div style={{ marginTop: 14, padding: 16, border: "1px solid #fbbf24", borderRadius: 8 }}>
    <h3>Review customer or supplier group</h3>
    <p><strong>{proposal.name}</strong> in <strong>{proposal.company}</strong></p>
    <p>Current group: <strong>{proposal.old_group}</strong><br />Proposed group: <strong>{proposal.new_group}</strong><br />Invoice TRN: {proposal.trn}</p>
    <p>Jaxfor Finance will apply this correction and fill any blank party details from the invoice. Existing opening balances and bill allocations will be checked for changes. The invoice stays unposted.</p>
    <p><a href={`/documents/${proposal.source_document_id}`} target="_blank" rel="noopener noreferrer">Review source invoice</a></p>
    {!canReview && <p>A CA admin must review and apply this correction.</p>}
    <label><input type="checkbox" checked={reviewed} disabled={disabled || busy || !canReview} onChange={event => setReviewed(event.target.checked)} /> I reviewed this party and approve the proposed group correction.</label>
    <p><button type="button" disabled={!reviewed || disabled || busy || !canReview} onClick={async () => {
      setBusy(true); setError(""); setMessage("");
      try {
        const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucherId}/review-party-group`, {
          method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}`, "Content-Type": "application/json" },
          body: JSON.stringify({ reviewed, proposal }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Party correction could not be verified");
        setMessage("Party correction verified in Tally. Refreshing the saved plan…");
        onVerified();
      } catch (caught) { setError(caught instanceof Error ? caught.message : "Party correction could not be verified"); }
      finally { setBusy(false); }
    }} style={{ padding: "10px 14px", border: "1px solid #d97706", borderRadius: 6 }}>{busy ? "Applying and verifying…" : "Apply reviewed correction & verify"}</button></p>
    {error && <p role="alert" style={{ color: "#b91c1c" }}>{error}</p>}
    {message && <p role="status">{message}</p>}
  </div>;
}
