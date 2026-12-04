"use client";
import { useEffect, useState } from "react";

type Stock = { name: string; quantity: string; unit_price: string; per: string; amount: string; ledger_name: string; cost_centre: string };
type Allocation = { stock_line_index: number; quantity: string; godown: string; batch: string };
const emptyDispatchFields = { delivery_note_no: "", date: "", dispatch_doc_no: "", dispatched_through: "", destination: "", carrier_name: "", bill_of_lading_no: "", bill_of_lading_date: "", motor_vehicle_no: "", consignee_name: "", consignee_address: "", consignee_state: "", consignee_country: "", notes: "" };
type Dispatch = typeof emptyDispatchFields & { allocations: Allocation[] };
const emptyDispatch: Dispatch = { ...emptyDispatchFields, allocations: [] };
const dispatchLabels: Record<keyof typeof emptyDispatchFields, string> = { delivery_note_no: "Delivery / receipt note number", date: "Delivery / receipt date", dispatch_doc_no: "Dispatch document number", dispatched_through: "Dispatched through", destination: "Destination", carrier_name: "Carrier / agent", bill_of_lading_no: "Bill of lading / LR-RR number", bill_of_lading_date: "Bill of lading / LR-RR date", motor_vehicle_no: "Vehicle number", consignee_name: "Consignee name", consignee_address: "Consignee address", consignee_state: "Consignee state / emirate", consignee_country: "Consignee country", notes: "Additional notes" };
export function TradingEditor({ voucher, onSaved, onDirtyChange }: { voucher: any; onSaved: (value: any) => void; onDirtyChange: (value: boolean) => void }) {
  const [mode, setMode] = useState("accounting_invoice"), [stock, setStock] = useState<Stock[]>([]), [dispatch, setDispatch] = useState<Dispatch[]>([]), [address, setAddress] = useState("");
  const [amount, setAmount] = useState("");
  const [taxAmount, setTaxAmount] = useState("");
  const [logisticsMode, setLogisticsMode] = useState("references_only"), [plan, setPlan] = useState<any>(null);
  const purchase = (voucher.voucher_type || "").toLowerCase() === "purchase";
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [dirty, setDirty] = useState(false);
  useEffect(() => { onDirtyChange(dirty || busy); }, [dirty, busy, onDirtyChange]);
  useEffect(() => { if (dirty) setPlan(null); }, [dirty]);
  useEffect(() => {
    if (dirty) return;
    setAmount(String(voucher.amount ?? voucher.total_amount ?? "")); setTaxAmount(String(voucher.tax_amount ?? 0));
    setMode(voucher.invoice_subtype || "accounting_invoice"); setAddress(voucher.party_address || "");
    setStock((voucher.stock_items || []).map((s: any) => ({ name: s.name || "", quantity: String(s.quantity ?? ""), unit_price: String(s.unit_price ?? ""), per: s.per || s.unit || "", amount: String(s.amount ?? ""), ledger_name: s.ledger_name || (voucher.voucher_type?.toLowerCase() === "purchase" ? "Purchase Account" : "Sales Account"), cost_centre: s.cost_centre || "" })));
    setLogisticsMode(voucher.logistics_mode || "references_only"); setPlan(null);
    const notes = purchase ? (voucher.receipt_notes?.length ? voucher.receipt_notes : voucher.delivery_notes) : voucher.delivery_notes;
    setDispatch((notes || []).map((d: any) => ({ ...Object.fromEntries(Object.keys(emptyDispatchFields).map(k => [k, d[k] || ""])), delivery_note_no: d.receipt_note_no || d.delivery_note_no || d.number || "", allocations: (d.allocations || []).map((a: any) => ({ ...a, quantity: String(a.quantity) })) })));
    setDirty(false);
  }, [voucher.id, voucher.updated_at]);
  if (!["sales", "purchase", "credit note", "debit note"].includes((voucher.voucher_type || "").toLowerCase())) return null;
  const editable = ["draft", "pending_approval"].includes(voucher.raw_status || voucher.status);
  const input = { padding: 8, border: "1px solid #d4d4d4", borderRadius: 5, width: "100%", minWidth: 90 };
  async function save() {
    setBusy(true); setError("");
    try {
      const notes = dispatch.map(d => ({ ...Object.fromEntries(Object.entries(d).filter(([k]) => k !== "delivery_note_no" && k !== "allocations").map(([k, v]) => [k, v || null])), [purchase ? "receipt_note_no" : "delivery_note_no"]: d.delivery_note_no, allocations: logisticsMode === "linked_notes" ? d.allocations : [] }));
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/trading-details`, { method: "PUT", headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` }, body: JSON.stringify({ expected_updated_at: voucher.updated_at, amount, tax_amount: taxAmount, invoice_subtype: mode, stock_items: mode === "item_invoice" ? stock.map(s => ({ ...s, cost_centre: s.cost_centre || null })) : [], delivery_notes: purchase ? [] : notes, receipt_notes: purchase ? notes : [], logistics_mode: logisticsMode, party_address: address || null }) });
      const result = await response.json(); if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail));
      onSaved(result); setDirty(false);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save invoice details"); } finally { setBusy(false); }
  }
  return <section style={{ background: "white", border: "1px solid #ddd", borderRadius: 10, padding: 20, marginBottom: 18 }}><h2>Invoice, stock & dispatch</h2><p>Save these details before submitting for approval. Stock allocations must match the ledger rows and invoice total. Saving returns the voucher to Draft.</p>
    {error && <p role="alert" style={{ color: "#b91c1c", whiteSpace: "pre-wrap" }}>{error}</p>}
    <fieldset disabled={!editable || busy} style={{ border: 0, padding: 0 }} onChange={() => setDirty(true)}>
      <label>Entry mode <select style={input} value={mode} onChange={e => { setMode(e.target.value); setDirty(true); }}><option value="item_invoice">Item Invoice</option><option value="accounting_invoice">Accounting Invoice</option><option value="as_voucher">As Voucher</option></select></label>
      <label>Invoice total (including VAT)<input style={input} type="number" min="0.01" step="0.01" value={amount} onChange={e => setAmount(e.target.value)} /></label>
      <label>VAT amount<input style={input} type="number" min="0" step="0.01" value={taxAmount} onChange={e => setTaxAmount(e.target.value)} /></label>
      <label>Party address<textarea style={input} value={address} onChange={e => setAddress(e.target.value)} /></label>
      {mode === "item_invoice" && <><h3>Stock allocations</h3><div style={{ overflowX: "auto" }}><table style={{ width: "100%" }}><thead><tr>{["Item", "Quantity", "Rate", "Per / unit", "Amount", "Ledger", "Cost centre", ""].map((l, i) => <th key={i}>{l}</th>)}</tr></thead><tbody>{stock.map((s, i) => <tr key={i}>{(["name", "quantity", "unit_price", "per", "amount", "ledger_name", "cost_centre"] as const).map(k => <td key={k}><input aria-label={`${k} row ${i + 1}`} style={input} type={["quantity", "unit_price", "amount"].includes(k) ? "number" : "text"} step={k === "amount" ? ".01" : ".000001"} min={0} value={s[k]} onChange={e => setStock(stock.map((r, n) => n === i ? { ...r, [k]: e.target.value } : r))} /></td>)}<td><button onClick={() => { setStock(stock.filter((_, n) => n !== i)); setDispatch(dispatch.map(d => ({ ...d, allocations: d.allocations.filter(a => a.stock_line_index !== i).map(a => ({ ...a, stock_line_index: a.stock_line_index > i ? a.stock_line_index - 1 : a.stock_line_index })) }))); setDirty(true); }}>Remove</button></td></tr>)}</tbody></table></div><button onClick={() => { setStock([...stock, { name: "", quantity: "", unit_price: "", per: "", amount: "", ledger_name: "", cost_centre: "" }]); setDirty(true); }}>Add stock line</button></>}
      <h3>{purchase ? "Purchase receipt details" : "Sales delivery details"}</h3>
      <label>Tally note workflow<select style={input} value={logisticsMode} onChange={e => setLogisticsMode(e.target.value)}><option value="references_only">Invoice references only (one shared transport header)</option><option value="linked_notes">Separate linked Tally stock notes</option></select></label>
      <p>{logisticsMode === "linked_notes" ? "Allocate each dated movement below. After approval, Clearbook posts and checks each note, then posts the linked invoice and confirms it does not move stock again. If interrupted, use recovery on this invoice; do not create a replacement." : "References do not create stock movements. Different transport headers or full carrier/consignee details require separate linked stock notes."}</p>
      {dispatch.map((d, i) => <div key={i} style={{ border: "1px solid #ddd", padding: 14, marginBottom: 12 }}><h4>{purchase ? "Receipt" : "Delivery"} {i + 1}</h4><div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(180px,1fr))", gap: 10 }}>{(Object.keys(emptyDispatchFields) as (keyof typeof emptyDispatchFields)[]).map(k => <label key={k}>{dispatchLabels[k]}<input style={input} type={k === "date" || k === "bill_of_lading_date" ? "date" : "text"} value={d[k] || ""} onChange={e => setDispatch(dispatch.map((r, n) => n === i ? { ...r, [k]: e.target.value } : r))} /></label>)}</div>
        {logisticsMode === "linked_notes" && <div><h4>Stock in this movement</h4>{d.allocations.map((a, j) => <div key={j} style={{ display: "flex", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
          <label>Invoice line<select style={input} value={a.stock_line_index} onChange={e => { setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: r.allocations.map((x, k) => k === j ? { ...x, stock_line_index: Number(e.target.value) } : x) } : r)); }} >{stock.map((s, n) => <option key={n} value={n}>{n + 1}. {s.name} ({s.quantity} {s.per})</option>)}</select></label>
          {(["quantity", "godown", "batch"] as const).map(k => <label key={k}>{k === "quantity" ? "Movement quantity" : k === "godown" ? "Tally godown" : "Tally batch"}<input style={input} type={k === "quantity" ? "number" : "text"} min="0.000001" step="0.000001" value={a[k]} onChange={e => setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: r.allocations.map((x, m) => m === j ? { ...x, [k]: e.target.value } : x) } : r))} /></label>)}
          <button onClick={() => { setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: r.allocations.filter((_, m) => m !== j) } : r)); setDirty(true); }}>Remove allocation</button>
        </div>)}<button disabled={!stock.length} onClick={() => { setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: [...r.allocations, { stock_line_index: 0, quantity: "", godown: "", batch: "" }] } : r)); setDirty(true); }}>Allocate stock line</button></div>}
        <button onClick={() => { setDispatch(dispatch.filter((_, n) => n !== i)); setDirty(true); }}>Remove note</button></div>)}
      <button onClick={() => { setDispatch([...dispatch, { ...emptyDispatch, allocations: [] }]); setDirty(true); }}>Add {purchase ? "receipt" : "delivery"} note</button> <button disabled={!dirty || busy} onClick={save}>{busy ? "Saving…" : "Save invoice details"}</button>{dirty && <p role="status">Unsaved invoice detail changes. Save before approval.</p>}
    </fieldset>
    {logisticsMode === "linked_notes" && <><button disabled={dirty || busy} onClick={async () => {
      setBusy(true); setError(""); try {
        const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/logistics-plan?check_tally=true`, { headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` } });
        const result = await response.json(); if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail)); setPlan(result);
      } catch (e) { setError(e instanceof Error ? e.message : "Could not load movement plan"); } finally { setBusy(false); }
    }}>Check Tally &amp; review saved plan</button>{plan && <div><p role="status">{plan.tally_readiness?.ready ? "Tally tracking, godowns and stock units checked. The normal review and approval steps are still required." : plan.tally_readiness?.reason || plan.requirements}</p>{plan.notes.map((n: any) => <div key={n.remote_id}><strong>{n.voucher_type} {n.number} — {n.details.date}</strong><p>Tracking reference: {n.tracking_number}</p><ul>{n.items.map((item: any) => <li key={item.stock_line_index}>{item.name}: {item.quantity} {item.per}; godown {item.godown}; batch {item.batch}</li>)}</ul></div>)}</div>}</>}
    {voucher.tally_linked_posting && <div style={{ marginTop: 16 }}><h3>Linked posting progress</h3><p>{voucher.tally_linked_posting.cancelled_at ? "Linked records were checked as cancelled." : voucher.tally_linked_posting.verified && ["synced_to_tally", "posted_to_tally"].includes(voucher.raw_status || voucher.status) ? "All notes and the invoice passed read-back and stock continuity checks." : "Posting is incomplete. Keep this invoice and recover its existing records."}</p><table style={{ width: "100%" }}><thead><tr><th>Record</th><th>Date</th><th>Status</th><th>Review needed</th></tr></thead><tbody>{Object.entries(voucher.tally_linked_posting.steps || {}).map(([id, s]: [string, any]) => <tr key={id}><td>{s.kind} {s.number}</td><td>{s.date}</td><td>{s.state.replaceAll("_", " ")}</td><td>{s.last_error || "—"}</td></tr>)}</tbody></table><p>To replace this invoice after a partial posting, first cancel every created note and the invoice in Tally. Clearbook checks their cancellation before allowing a replacement.</p></div>}
  </section>;
}
