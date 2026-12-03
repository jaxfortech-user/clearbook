"use client";
import { useEffect, useState } from "react";

type Stock = { name: string; quantity: string; unit_price: string; per: string; amount: string; ledger_name: string; cost_centre: string };
type Dispatch = { delivery_note_no: string; date: string; dispatch_doc_no: string; dispatched_through: string; destination: string; carrier_name: string; bill_of_lading_no: string; motor_vehicle_no: string; consignee_name: string; consignee_address: string; notes: string };
const emptyDispatch: Dispatch = { delivery_note_no: "", date: "", dispatch_doc_no: "", dispatched_through: "", destination: "", carrier_name: "", bill_of_lading_no: "", motor_vehicle_no: "", consignee_name: "", consignee_address: "", notes: "" };
const dispatchLabels: Record<keyof Dispatch, string> = { delivery_note_no: "Delivery / receipt note number", date: "Delivery / receipt date", dispatch_doc_no: "Dispatch document number", dispatched_through: "Dispatched through", destination: "Destination", carrier_name: "Carrier", bill_of_lading_no: "Bill of lading number", motor_vehicle_no: "Vehicle number", consignee_name: "Consignee name", consignee_address: "Consignee address", notes: "Additional notes" };
export function TradingEditor({ voucher, onSaved, onDirtyChange }: { voucher: any; onSaved: (value: any) => void; onDirtyChange: (value: boolean) => void }) {
  const [mode, setMode] = useState("accounting_invoice"), [stock, setStock] = useState<Stock[]>([]), [dispatch, setDispatch] = useState<Dispatch[]>([]), [address, setAddress] = useState("");
  const [amount, setAmount] = useState("");
  const [taxAmount, setTaxAmount] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [dirty, setDirty] = useState(false);
  useEffect(() => { onDirtyChange(dirty || busy); }, [dirty, busy, onDirtyChange]);
  useEffect(() => {
    if (dirty) return;
    setAmount(String(voucher.amount ?? voucher.total_amount ?? "")); setTaxAmount(String(voucher.tax_amount ?? 0));
    setMode(voucher.invoice_subtype || "accounting_invoice"); setAddress(voucher.party_address || "");
    setStock((voucher.stock_items || []).map((s: any) => ({ name: s.name || "", quantity: String(s.quantity ?? ""), unit_price: String(s.unit_price ?? ""), per: s.per || s.unit || "", amount: String(s.amount ?? ""), ledger_name: s.ledger_name || (voucher.voucher_type?.toLowerCase() === "purchase" ? "Purchase Account" : "Sales Account"), cost_centre: s.cost_centre || "" })));
    setDispatch((voucher.delivery_notes || []).map((d: any) => ({ ...emptyDispatch, ...d, delivery_note_no: d.delivery_note_no || d.number || "" })));
    setDirty(false);
  }, [voucher.id, voucher.updated_at]);
  if (!["sales", "purchase", "credit note", "debit note"].includes((voucher.voucher_type || "").toLowerCase())) return null;
  const editable = ["draft", "pending_approval"].includes(voucher.raw_status || voucher.status);
  const input = { padding: 8, border: "1px solid #d4d4d4", borderRadius: 5, width: "100%", minWidth: 90 };
  async function save() {
    setBusy(true); setError("");
    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/trading-details`, { method: "PUT", headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` }, body: JSON.stringify({ expected_updated_at: voucher.updated_at, amount, tax_amount: taxAmount, invoice_subtype: mode, stock_items: mode === "item_invoice" ? stock.map(s => ({ ...s, cost_centre: s.cost_centre || null })) : [], delivery_notes: dispatch.map(d => Object.fromEntries(Object.entries(d).map(([k, v]) => [k, v || null]))), party_address: address || null }) });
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
      {mode === "item_invoice" && <><h3>Stock allocations</h3><div style={{ overflowX: "auto" }}><table style={{ width: "100%" }}><thead><tr>{["Item", "Quantity", "Rate", "Per / unit", "Amount", "Ledger", "Cost centre", ""].map((l, i) => <th key={i}>{l}</th>)}</tr></thead><tbody>{stock.map((s, i) => <tr key={i}>{(["name", "quantity", "unit_price", "per", "amount", "ledger_name", "cost_centre"] as const).map(k => <td key={k}><input aria-label={`${k} row ${i + 1}`} style={input} type={["quantity", "unit_price", "amount"].includes(k) ? "number" : "text"} step={k === "amount" ? ".01" : ".000001"} min={0} value={s[k]} onChange={e => setStock(stock.map((r, n) => n === i ? { ...r, [k]: e.target.value } : r))} /></td>)}<td><button onClick={() => { setStock(stock.filter((_, n) => n !== i)); setDirty(true); }}>Remove</button></td></tr>)}</tbody></table></div><button onClick={() => { setStock([...stock, { name: "", quantity: "", unit_price: "", per: "", amount: "", ledger_name: "", cost_centre: "" }]); setDirty(true); }}>Add stock line</button></>}
      <h3>Delivery / receipt notes</h3><p>Each delivery keeps its own date and transport details. Delivery-note references do not post a second stock movement.</p>
      {dispatch.map((d, i) => <div key={i} style={{ border: "1px solid #ddd", padding: 14, marginBottom: 12 }}><h4>Delivery {i + 1}</h4><div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(180px,1fr))", gap: 10 }}>{(Object.keys(emptyDispatch) as (keyof Dispatch)[]).map(k => <label key={k}>{dispatchLabels[k]}<input style={input} type={k === "date" ? "date" : "text"} value={d[k] || ""} onChange={e => setDispatch(dispatch.map((r, n) => n === i ? { ...r, [k]: e.target.value } : r))} /></label>)}</div><button onClick={() => { setDispatch(dispatch.filter((_, n) => n !== i)); setDirty(true); }}>Remove delivery</button></div>)}
      <button onClick={() => { setDispatch([...dispatch, { ...emptyDispatch }]); setDirty(true); }}>Add delivery / receipt note</button> <button disabled={!dirty || busy} onClick={save}>{busy ? "Saving…" : "Save invoice details"}</button>{dirty && <p role="status">Unsaved invoice detail changes. Save before approval.</p>}
    </fieldset>
  </section>;
}
