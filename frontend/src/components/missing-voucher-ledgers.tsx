"use client";
import { useEffect, useState } from "react";

export function MissingVoucherLedgers({ plan, voucherId, disabled, onCreated }: {
  plan: any; voucherId: string; disabled: boolean; onCreated: () => void;
}) {
  const [approved, setApproved] = useState(false), [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const items = (plan?.tally_readiness?.issues || []).filter((issue: any) => issue.code === "ledger_missing" && issue.proposed_ledger).map((issue: any) => issue.proposed_ledger);
  const automatic = (plan?.tally_readiness?.automatic_setup || []).filter((issue: any) => issue.proposed_ledger).map((issue: any) => issue.proposed_ledger);
  const signature = JSON.stringify([voucherId, plan?.tally_inventory?.company_guid, items]);
  useEffect(() => { setApproved(false); }, [signature]);
  if (automatic.length) return <div role="status" style={{ marginTop: 14, padding: 16, border: "1px solid #c7d2fe", borderRadius: 8 }}>
    <h3>Invoice ledgers prepared for automatic setup</h3>
    <p>When a CA admin posts this approved invoice, Jaxfor Finance will create and verify these missing ledgers in <strong>{plan?.tally_inventory?.company}</strong> before posting:</p>
    <ul>{automatic.map((item: any) => <li key={item.name}><strong>{item.name}</strong> — {item.group}</li>)}</ul>
  </div>;
  if (!items.length) return message ? <p role="status">{message}</p> : null;
  return <div style={{ marginTop: 14, padding: 16, border: "1px solid #c7d2fe", borderRadius: 8 }}>
    <h3>Missing invoice ledgers</h3>
    <p>Jaxfor Finance can create these ledgers in <strong>{plan?.tally_inventory?.company}</strong> and verify them. The invoice stays unposted.</p>
    <ul>{items.map((item: any) => <li key={item.name}><strong>{item.name}</strong> — {item.group}</li>)}</ul>
    <label><input type="checkbox" checked={approved} disabled={disabled || busy} onChange={e => setApproved(e.target.checked)} /> I reviewed these ledger names and groups and approve their creation in this company.</label>
    <p><button type="button" disabled={!approved || disabled || busy || !plan?.tally_inventory?.company_guid} onClick={async () => {
      setBusy(true); setError(""); setMessage("");
      try {
        const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucherId}/setup-ledgers`, {
          method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}`, "Content-Type": "application/json" },
          body: JSON.stringify({ reviewed: approved, company_guid: plan.tally_inventory.company_guid, ledgers: items }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Ledger creation could not be verified");
        setMessage("Invoice ledgers verified in Tally. Click Check Tally & review saved plan again to refresh readiness.");
        onCreated();
      } catch (e) { setError(e instanceof Error ? e.message : "Ledger creation could not be verified"); }
      finally { setBusy(false); }
    }} style={{ padding: "10px 14px", border: "1px solid #c7d2fe", borderRadius: 6, cursor: "pointer" }}>{busy ? "Creating and verifying…" : "Create & verify reviewed ledgers"}</button></p>
    {error && <p role="alert" style={{ color: "#b91c1c" }}>{error}</p>}
    {message && <p role="status">{message}</p>}
  </div>;
}
