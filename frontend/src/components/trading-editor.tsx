"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { uploadDocument } from "@/lib/api";

type Stock = { name: string; quantity: string; unit_price: string; per: string; amount: string; ledger_name: string; cost_centre: string };
type Allocation = { stock_line_index: number; quantity: string; godown: string; batch: string };
const emptyDispatchFields = { delivery_note_no: "", date: "", dispatch_doc_no: "", dispatched_through: "", destination: "", carrier_name: "", bill_of_lading_no: "", bill_of_lading_date: "", motor_vehicle_no: "", consignee_name: "", consignee_address: "", consignee_state: "", consignee_country: "", notes: "" };
type Dispatch = typeof emptyDispatchFields & { allocations: Allocation[] };
const emptyDispatch: Dispatch = { ...emptyDispatchFields, allocations: [] };
const inventoryMappingKey = (value: string) => value.trim().replace(/\s+/g, " ").toLowerCase();
const locationTerms = new Set(["warehouse", "location", "godown", "store", "depot", "site"]);
function suggestGodown(source: string, choices: string[]) {
  const tokens = (value: string) => new Set(inventoryMappingKey(value).split(/[^a-z0-9]+/).filter(Boolean).map(token => locationTerms.has(token) ? "site" : token));
  const sourceTokens = tokens(source);
  if (!sourceTokens.size) return null;
  const ranked = choices.map(name => {
    const candidateTokens = tokens(name);
    const shared = [...sourceTokens].filter(token => candidateTokens.has(token)).length;
    const score = shared / Math.min(sourceTokens.size, candidateTokens.size || 1);
    return { name, score };
  }).sort((a, b) => b.score - a.score || a.name.localeCompare(b.name));
  if (!ranked.length || ranked[0].score < 0.6) return null;
  if (ranked[1] && ranked[1].score === ranked[0].score) return null;
  return ranked[0].name;
}
function inventoryWords(value: string) {
  return new Set(inventoryMappingKey(value).replace(/(\d+(?:\.\d+)?)\s*(mm|cm|m|inch|in)\b/g, "$1$2").split(/[^a-z0-9.]+/).filter(Boolean));
}
function equivalentUnit(left: string, right: string) {
  const a = inventoryMappingKey(left), b = inventoryMappingKey(right);
  const groups = [["m", "meter", "meters", "metre", "metres"], ["pc", "pcs", "piece", "pieces", "no", "nos", "number", "numbers"], ["kg", "kgs", "kilogram", "kilograms"], ["l", "lt", "ltr", "litre", "litres", "liter", "liters"]];
  if (!a || !b) return a === b;
  return a === b || groups.some(group => group.includes(a) && group.includes(b));
}
function suggestStockItem(source: string, choices: string[]) {
  const sourceWords = inventoryWords(source);
  const requiredWords = [...sourceWords].filter(word => !["stock", "item", "product"].includes(word));
  if (!requiredWords.length) return null;
  const ranked = choices.map(name => {
    const candidateWords = inventoryWords(name);
    const dimensions = requiredWords.filter(word => /^\d/.test(word));
    const hasDimensions = dimensions.every(word => candidateWords.has(word));
    const shared = requiredWords.filter(word => candidateWords.has(word)).length;
    const score = (2 * shared) / (requiredWords.length + candidateWords.size);
    return { name, score, valid: hasDimensions };
  }).filter(row => row.valid).sort((a, b) => b.score - a.score || a.name.localeCompare(b.name));
  if (!ranked.length || ranked[0].score < 0.8) return null;
  if (ranked[1] && ranked[1].score === ranked[0].score) return null;
  return ranked[0].name;
}
const dispatchLabels: Record<keyof typeof emptyDispatchFields, string> = { delivery_note_no: "Delivery / receipt note number", date: "Delivery / receipt date", dispatch_doc_no: "Dispatch document number", dispatched_through: "Dispatched through", destination: "Destination", carrier_name: "Carrier / agent", bill_of_lading_no: "Bill of lading / LR-RR number", bill_of_lading_date: "Bill of lading / LR-RR date", motor_vehicle_no: "Vehicle number", consignee_name: "Consignee name", consignee_address: "Consignee address", consignee_state: "Consignee state / emirate", consignee_country: "Consignee country", notes: "Additional notes" };
export function TradingEditor({ voucher, onSaved, onDirtyChange }: { voucher: any; onSaved: (value: any) => void; onDirtyChange: (value: boolean) => void }) {
  const [mode, setMode] = useState("accounting_invoice"), [stock, setStock] = useState<Stock[]>([]), [dispatch, setDispatch] = useState<Dispatch[]>([]), [address, setAddress] = useState("");
  const [amount, setAmount] = useState("");
  const [taxAmount, setTaxAmount] = useState("");
  const [logisticsMode, setLogisticsMode] = useState("references_only"), [plan, setPlan] = useState<any>(null);
  const [tallyInventory, setTallyInventory] = useState<any>(null), [inventoryBusy, setInventoryBusy] = useState(false);
  const [mappingBusy, setMappingBusy] = useState(false);
  const [stockSetup, setStockSetup] = useState<Record<number, { unit: string; parent_group: string }>>({});
  const [inventoryNotice, setInventoryNotice] = useState("");
  const [allocating, setAllocating] = useState(false), [allocationMessage, setAllocationMessage] = useState("");
  const [supportingUploadBusy, setSupportingUploadBusy] = useState(false);
  const supportingFilesRef = useRef<HTMLInputElement>(null);
  const autoAllocationAttemptedFor = useRef<string | null>(null);
  const autoInventoryAttemptedFor = useRef<string | null>(null);
  const purchase = (voucher.voucher_type || "").toLowerCase() === "purchase";
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [dirty, setDirty] = useState(false);
  useEffect(() => { onDirtyChange(dirty || busy); }, [dirty, busy, onDirtyChange]);
  useEffect(() => { if (dirty) setPlan(null); }, [dirty]);
  useEffect(() => {
    if (dirty) return;
    setAmount(String(voucher.amount ?? voucher.total_amount ?? "")); setTaxAmount(String(voucher.tax_amount ?? 0));
    setMode(voucher.invoice_subtype || "accounting_invoice"); setAddress(voucher.party_address || "");
    setStock((voucher.stock_items || []).map((s: any) => ({ name: s.name || "", quantity: String(s.quantity ?? ""), unit_price: String(s.unit_price ?? ""), per: s.per || s.unit || "", amount: String(s.amount ?? ""), ledger_name: s.ledger_name || (voucher.voucher_type?.toLowerCase() === "purchase" ? "Purchase Account" : "Sales Account"), cost_centre: s.cost_centre || "" })));
    const notes = purchase ? (voucher.receipt_notes?.length ? voucher.receipt_notes : voucher.delivery_notes) : voucher.delivery_notes;
    const normalizedNotes = (notes || []).map((d: any) => ({ ...Object.fromEntries(Object.keys(emptyDispatchFields).map(k => [k, d[k] || ""])), delivery_note_no: d.receipt_note_no || d.delivery_note_no || d.number || "", allocations: (d.allocations || []).map((a: any) => ({ ...a, quantity: String(a.quantity) })) }));
    setLogisticsMode(voucher.logistics_mode || "references_only");
    setDispatch(normalizedNotes); setPlan(null);
    setAllocationMessage("");
    setTallyInventory(null);
    setStockSetup({}); setInventoryNotice("");
    setDirty(false);
  }, [voucher.id, voucher.updated_at]);
  const fillDeliveryQuantities = useCallback(async () => {
    setAllocating(true); setAllocationMessage(""); setError("");
    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/auto-allocate-deliveries`, { method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` } });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Could not match the delivery note documents");
      onSaved(result); setLogisticsMode("linked_notes"); setDirty(false); setAllocationMessage("Delivery quantities were filled from the matching source documents. Review them before saving or approval.");
    } catch (e) {
      setAllocationMessage(e instanceof Error ? e.message : "Could not match delivery note documents");
    } finally {
      setAllocating(false);
    }
  }, [voucher.id, onSaved]);
  const uploadSupportingDocuments = useCallback(async (files: FileList | null) => {
    if (!files?.length) return;
    const clientId = voucher.client_id || voucher.client;
    if (!clientId) { setAllocationMessage("This voucher has no linked client. Link a client before uploading supporting documents."); return; }
    setSupportingUploadBusy(true);
    setAllocationMessage(`Uploading ${files.length} supporting document${files.length === 1 ? "" : "s"}…`);
    try {
      for (const file of Array.from(files)) await uploadDocument(file, clientId);
      setAllocationMessage("Documents uploaded. Clearbook is extracting them and will match the delivery references and quantities automatically…");
      // Extraction runs asynchronously. Poll the safe server-side allocator so
      // the user does not have to return later and press a manual-fill action.
      for (let attempt = 0; attempt < 24; attempt++) {
        if (attempt) await new Promise(resolve => setTimeout(resolve, 3000));
        const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/auto-allocate-deliveries`, {
          method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` },
        });
        const result = await response.json();
        if (response.ok) {
          onSaved(result); setLogisticsMode("linked_notes"); setDirty(false);
          setAllocationMessage("Supporting notes matched. Quantities, godown and batch were filled from the extracted documents. Review before saving or approval.");
          return;
        }
        const detail = typeof result.detail === "string" ? result.detail : "Clearbook could not safely match the uploaded documents.";
        const extractionMayStillBeRunning = detail.startsWith("No extracted delivery note documents linked") ||
          detail.startsWith("Source delivery notes are missing for:");
        if (response.status !== 422 || !extractionMayStillBeRunning || attempt === 23) throw new Error(detail);
        setAllocationMessage(`${detail} Clearbook will retry while extraction completes.`);
      }
    } catch (e) {
      setAllocationMessage(e instanceof Error ? e.message : "Supporting documents could not be matched. Review the uploaded files and retry.");
    } finally {
      setSupportingUploadBusy(false);
      if (supportingFilesRef.current) supportingFilesRef.current.value = "";
    }
  }, [voucher.id, voucher.client_id, voucher.client, onSaved]);
  useEffect(() => {
    const notes = voucher.delivery_notes || [];
    const datedMovements = new Set(notes.map((note: any) => note.date).filter(Boolean));
    const hasAllocations = notes.some((note: any) => (note.allocations || []).length > 0);
    const status = voucher.raw_status || voucher.status;
    if (autoAllocationAttemptedFor.current === voucher.id ||
        (voucher.voucher_type || "").toLowerCase() !== "sales" ||
        voucher.invoice_subtype !== "item_invoice" ||
        !["draft", "pending_approval"].includes(status) ||
        voucher.tally_linked_posting || datedMovements.size < 2 || hasAllocations) return;

    autoAllocationAttemptedFor.current = voucher.id;
    setLogisticsMode("linked_notes");
    setAllocationMessage("Checking source delivery notes for item quantities, godown and batch…");
    void fillDeliveryQuantities();
  }, [voucher.id, voucher.voucher_type, voucher.invoice_subtype, voucher.delivery_notes, voucher.raw_status, voucher.status, voucher.tally_linked_posting, fillDeliveryQuantities]);
  useEffect(() => {
    if (logisticsMode !== "linked_notes" || autoInventoryAttemptedFor.current === voucher.id ||
        !["draft", "pending_approval"].includes(voucher.raw_status || voucher.status)) return;
    autoInventoryAttemptedFor.current = voucher.id;
    void (async () => {
      setInventoryBusy(true);
      try {
        const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/tally-inventory/resolve`, { method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` } });
        const result = await response.json();
        if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Could not sync Tally inventory");
        setTallyInventory(result);
      } catch (e) { setError(e instanceof Error ? e.message : "Could not sync Tally inventory"); }
      finally { setInventoryBusy(false); }
    })();
  }, [voucher.id, logisticsMode, voucher.raw_status, voucher.status]);
  if (!["sales", "purchase", "credit note", "debit note"].includes((voucher.voucher_type || "").toLowerCase())) return null;
  const editable = ["draft", "pending_approval"].includes(voucher.raw_status || voucher.status);
  const supportingNotesMatched = !purchase && mode === "item_invoice" && dispatch.length > 0 &&
    dispatch.every(note => note.allocations.length > 0);
  const input = { padding: "9px 11px", border: "1px solid #d1d5db", borderRadius: 7, width: "100%", minWidth: 0, maxWidth: "100%", marginTop: 5, background: "#fff", color: "#111827", font: "inherit", boxSizing: "border-box" as const };
  const button = { padding: "9px 13px", border: "1px solid #d1d5db", borderRadius: 7, background: "#fff", color: "#374151", fontWeight: 600, cursor: "pointer" };
  const primaryButton = { ...button, border: "1px solid #4f5fe8", background: "#4f5fe8", color: "#fff" };
  const dangerButton = { ...button, border: "1px solid #fecaca", color: "#b91c1c", background: "#fff" };
  async function loadTallyInventory() {
    setInventoryBusy(true); setError("");
    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/tally-inventory/resolve`, { method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` } });
      const result = await response.json(); if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Could not sync Tally inventory");
      setTallyInventory(result);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not sync Tally inventory"); }
    finally { setInventoryBusy(false); }
  }
  async function saveInventoryMapping(sourceKind: "godowns" | "stock_items" | "batches", sourceName: string, tallyName: string, stockItemName?: string, tallyUnit?: string) {
    if (!tallyInventory?.company_guid || !sourceName.trim() || !tallyName.trim()) return;
    const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/tally-inventory-mapping`, {
      method: "PUT", headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` },
      body: JSON.stringify({ company_guid: tallyInventory.company_guid, source_kind: sourceKind, source_name: sourceName, tally_name: tallyName, stock_item_name: stockItemName || null, tally_unit: tallyUnit || null })
    });
    const result = await response.json(); if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Could not save the company mapping");
    const mappingKey = sourceKind === "batches"
      ? `${inventoryMappingKey(stockItemName || "")}::${inventoryMappingKey(sourceName)}`
      : inventoryMappingKey(sourceName);
    setTallyInventory((previous: any) => ({ ...previous, mappings: { ...(previous?.mappings || {}), [sourceKind]: { ...(previous?.mappings?.[sourceKind] || {}), [mappingKey]: result.tally_name } } }));
  }
  async function chooseStockMaster(index: number, tallyName: string) {
    const source = stock[index]?.name || "";
    const master = tallyInventory?.stock_items?.find((row: any) => row.name === tallyName);
    if (!master) return;
    const existing = tallyInventory?.mappings?.stock_items?.[inventoryMappingKey(source)];
    const existingName = (typeof existing === "string" ? existing : existing?.name) || tallyInventory?.stock_items?.find((row: any) => inventoryMappingKey(row.name) === inventoryMappingKey(source))?.name || source;
    setMappingBusy(true); setError("");
    try {
      if (source && (existingName !== master.name || stock[index]?.per !== master.unit)) await saveInventoryMapping("stock_items", source, master.name, undefined, master.unit);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save the stock item mapping"); }
    finally { setMappingBusy(false); }
  }
  async function createStockMaster(index: number) {
    const source = stock[index];
    const setup = stockSetup[index];
    if (!source?.name || !setup?.unit || !setup?.parent_group || !tallyInventory?.company_guid) return;
    setMappingBusy(true); setError(""); setInventoryNotice("");
    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/tally-inventory/stock-item`, {
        method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` },
        body: JSON.stringify({ company_guid: tallyInventory.company_guid, name: source.name, unit: setup.unit, parent_group: setup.parent_group })
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Could not create the Tally stock item");
      setTallyInventory((previous: any) => ({ ...result, mappings: previous?.company_guid === result.company_guid ? previous.mappings : {} }));
      setPlan(null);
      setInventoryNotice(result.message || `Stock item '${source.name}' was created and verified in Tally.`);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not create and verify the Tally stock item"); }
    finally { setMappingBusy(false); }
  }
  async function chooseGodown(source: string, tallyName: string) {
    if (!tallyName) return;
    setMappingBusy(true); setError("");
    try {
      if (source && source !== tallyName) await saveInventoryMapping("godowns", source, tallyName);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save the godown mapping"); }
    finally { setMappingBusy(false); }
  }
  async function chooseBatch(stockIndex: number, source: string, tallyName: string) {
    if (!tallyName) return;
    setMappingBusy(true); setError("");
    try {
      const sourceItem = stock[stockIndex]?.name || "";
      const itemMap = tallyInventory?.mappings?.stock_items?.[inventoryMappingKey(sourceItem)];
      const exactItem = tallyInventory?.stock_items?.find((row: any) => inventoryMappingKey(row.name) === inventoryMappingKey(sourceItem));
      const tallyItem = (typeof itemMap === "string" ? itemMap : itemMap?.name) || exactItem?.name || sourceItem;
      if (source && source !== tallyName) await saveInventoryMapping("batches", source, tallyName, tallyItem);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save the batch mapping"); }
    finally { setMappingBusy(false); }
  }
  async function save() {
    setBusy(true); setError("");
    try {
      const notes = dispatch.map(d => ({ ...Object.fromEntries(Object.entries(d).filter(([k]) => k !== "delivery_note_no" && k !== "allocations").map(([k, v]) => [k, v || null])), [purchase ? "receipt_note_no" : "delivery_note_no"]: d.delivery_note_no, allocations: logisticsMode === "linked_notes" ? d.allocations : [] }));
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/trading-details`, { method: "PUT", headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` }, body: JSON.stringify({ expected_updated_at: voucher.updated_at, amount, tax_amount: taxAmount, invoice_subtype: mode, stock_items: mode === "item_invoice" ? stock.map(s => ({ ...s, cost_centre: s.cost_centre || null })) : [], delivery_notes: purchase ? [] : notes, receipt_notes: purchase ? notes : [], logistics_mode: logisticsMode, party_address: address || null }) });
      const result = await response.json(); if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail));
      onSaved(result); setDirty(false);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save invoice details"); } finally { setBusy(false); }
  }
  return <section style={{ background: "white", border: "1px solid #e5e7eb", borderRadius: 12, padding: "clamp(14px, 3vw, 22px)", marginBottom: 18, boxShadow: "0 1px 3px rgba(15,23,42,.04)", minWidth: 0, maxWidth: "100%", overflow: "hidden" }}><div style={{ marginBottom: 18 }}><h2 style={{ margin: 0, fontSize: 20, color: "#111827" }}>Invoice, stock &amp; dispatch</h2><p style={{ margin: "6px 0 0", color: "#6b7280", lineHeight: 1.5 }}>Review invoice mode, stock and delivery details before approval. Saving changes returns the voucher to Draft.</p></div>
    {error && <p role="alert" style={{ color: "#b91c1c", whiteSpace: "pre-wrap" }}>{error}</p>}
    <fieldset disabled={!editable || busy || mappingBusy} style={{ border: 0, padding: 0, margin: 0 }} onChange={() => setDirty(true)}>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(220px,1fr))", gap: 14, padding: 16, background: "#f9fafb", border: "1px solid #eef0f3", borderRadius: 9 }}>
      <label style={{ display: "block", fontWeight: 600, color: "#374151" }}>Entry mode<select style={input} value={mode} onChange={e => { setMode(e.target.value); setDirty(true); }}><option value="item_invoice">Item Invoice</option><option value="accounting_invoice">Accounting Invoice</option><option value="as_voucher">As Voucher</option></select></label>
      <label style={{ display: "block", fontWeight: 600, color: "#374151" }}>Invoice total (including VAT)<input style={input} type="number" min="0.01" step="0.01" value={amount} onChange={e => setAmount(e.target.value)} /></label>
      <label style={{ display: "block", fontWeight: 600, color: "#374151" }}>VAT amount<input style={input} type="number" min="0" step="0.01" value={taxAmount} onChange={e => setTaxAmount(e.target.value)} /></label>
      <label style={{ display: "block", fontWeight: 600, color: "#374151" }}>Party address<textarea style={input} value={address} onChange={e => setAddress(e.target.value)} /></label>
      </div>
      {mode === "item_invoice" && <>
        <div style={{ margin: "22px 0 10px" }}><h3 style={{ margin: 0 }}>Stock lines</h3><p style={{ margin: "4px 0", color: "#6b7280" }}>Check item, quantity, rate and ledger against the invoice.</p></div>
        <div style={{ maxWidth: "100%", overflowX: "auto", overscrollBehaviorX: "contain" }}>
          <table style={{ width: "100%", minWidth: 760, borderCollapse: "collapse" }}>
            <thead><tr>{["Item", "Quantity", "Rate", "Per / unit", "Amount", "Ledger", "Cost centre", ""].map((label, index) => <th key={index} style={{ textAlign: "left", padding: 8, color: "#6b7280", fontSize: 12 }}>{label}</th>)}</tr></thead>
            <tbody>{stock.map((s, i) => {
              const itemMap = tallyInventory?.mappings?.stock_items?.[inventoryMappingKey(s.name)];
              const exactItem = tallyInventory?.stock_items?.find((row: any) => inventoryMappingKey(row.name) === inventoryMappingKey(s.name));
              const selectedItem = (typeof itemMap === "string" ? itemMap : itemMap?.name) || exactItem?.name || s.name;
              return <tr key={i}>{(["name", "quantity", "unit_price", "per", "amount", "ledger_name", "cost_centre"] as const).map(k => <td key={k} style={{ padding: 4 }}>
                {k === "name" && tallyInventory ? <input aria-label={`Tally stock item row ${i + 1}`} style={input} value={selectedItem} readOnly title="Use the Inventory matching section above to confirm a Tally item" /> : <input aria-label={`${k} row ${i + 1}`} style={input} type={["quantity", "unit_price", "amount"].includes(k) ? "number" : "text"} step={k === "amount" ? ".01" : ".000001"} min={0} value={s[k]} onChange={e => setStock(stock.map((row, n) => n === i ? { ...row, [k]: e.target.value } : row))} />}
              </td>)}<td><button type="button" style={dangerButton} onClick={() => { setStock(stock.filter((_, n) => n !== i)); setDispatch(dispatch.map(d => ({ ...d, allocations: d.allocations.filter(a => a.stock_line_index !== i).map(a => ({ ...a, stock_line_index: a.stock_line_index > i ? a.stock_line_index - 1 : a.stock_line_index })) }))); setDirty(true); }}>Remove</button></td></tr>;
            })}</tbody>
          </table>
        </div>
        <button type="button" style={button} onClick={() => { setStock([...stock, { name: "", quantity: "", unit_price: "", per: "", amount: "", ledger_name: "", cost_centre: "" }]); setDirty(true); }}>Add stock line</button>
      </>}
      <div style={{ margin: "24px 0 12px", paddingTop: 18, borderTop: "1px solid #e5e7eb" }}><h3 style={{ margin: 0 }}>{purchase ? "Purchase receipt details" : "Sales delivery details"}</h3><p style={{ color: "#6b7280", margin: "5px 0 12px" }}>Review the movement dates, references and dispatch information from the source documents.</p></div>
      <label style={{ display: "block", maxWidth: 520, fontWeight: 600, color: "#374151" }}>Tally note workflow<select style={input} value={logisticsMode} onChange={e => { setLogisticsMode(e.target.value); setDirty(true); }}><option value="references_only">Invoice references only (no stock movement)</option><option value="linked_notes">Separate linked Tally stock notes (stock movement)</option></select></label>
      {logisticsMode === "linked_notes" && <div style={{ marginTop: 12, padding: 12, background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 8 }}><button type="button" style={button} disabled={!editable || inventoryBusy || busy} onClick={() => void loadTallyInventory()}>{inventoryBusy ? "Syncing Tally inventory…" : tallyInventory ? "Refresh Tally inventory" : "Sync Tally inventory"}</button>{tallyInventory && <p role="status" style={{ margin: "8px 0 0", color: "#475569" }}>Connected company: {tallyInventory.company} · {tallyInventory.godowns.length} godowns · {tallyInventory.stock_items.length} stock items · Synced {new Date(tallyInventory.synced_at).toLocaleString()}</p>}{tallyInventory?.master_warnings?.map((warning: string) => <p key={warning} role="status" style={{ margin: "8px 0 0", color: "#9a3412" }}>{warning} Some inventory matches may be unavailable until Tally returns this master list.</p>)}<p style={{ margin: "6px 0 0", color: "#64748b", lineHeight: 1.45 }}>Clearbook reads the live company masters. Confirmed name mappings are saved for this Tally company only.</p></div>}
      {logisticsMode === "linked_notes" && mode === "item_invoice" && tallyInventory && <div style={{ marginTop: 14, padding: 14, border: "1px solid #dbeafe", borderRadius: 9, background: "#f8fbff" }}>
        <h3 style={{ margin: "0 0 5px", color: "#1e3a8a" }}>Inventory matching</h3>
        <p style={{ margin: "0 0 12px", color: "#475569", lineHeight: 1.5 }}>Clearbook matches clear names automatically. Confirm an uncertain item once and Clearbook will remember it for this company and future documents. If the item is not in Tally, create it here using a live stock group from this company. Clearbook verifies the new master before it can be used.</p>
        {stock.map((s, i) => {
          const itemMap = tallyInventory.mappings?.stock_items?.[inventoryMappingKey(s.name)];
          const mappedName = (typeof itemMap === "string" ? itemMap : itemMap?.name) || "";
          const exactItem = tallyInventory.stock_items.find((row: any) => inventoryMappingKey(row.name) === inventoryMappingKey(s.name));
          const selectedName = mappedName || exactItem?.name || "";
          const selectedMaster = tallyInventory.stock_items.find((row: any) => row.name === selectedName);
          const unitMap = typeof itemMap === "object" ? itemMap?.unit : tallyInventory.mappings?.units?.[inventoryMappingKey(s.per)];
          const unitOk = !selectedMaster?.unit || equivalentUnit(unitMap || s.per, selectedMaster.unit);
          const matched = Boolean(selectedMaster && unitOk);
          const suggestion = !matched ? suggestStockItem(s.name, tallyInventory.stock_items.map((row: any) => row.name)) : null;
          const setup = stockSetup[i] || { unit: s.per || "", parent_group: "" };
          const sameNameExists = tallyInventory.stock_items.some((row: any) => inventoryMappingKey(row.name) === inventoryMappingKey(s.name));
          return <div key={`${s.name}-${i}`} style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(220px,1fr))", gap: 10, alignItems: "start", padding: "10px 0", borderTop: i ? "1px solid #e2e8f0" : undefined }}>
            <div><strong>{s.name || `Invoice item ${i + 1}`}</strong><div style={{ color: "#64748b", fontSize: 13 }}>Invoice unit: {s.per || "not specified"}</div></div>
            <div><select aria-label={`Match ${s.name} to a Tally item`} style={input} value={matched ? selectedName : ""} disabled={!editable || mappingBusy} onChange={e => { e.stopPropagation(); void chooseStockMaster(i, e.target.value); }}><option value="">Choose the equivalent Tally item…</option>{tallyInventory.stock_items.map((row: any) => <option key={row.name} value={row.name}>{row.name}{row.unit ? ` · ${row.unit}` : ""}</option>)}</select>{suggestion && <small style={{ display: "block", marginTop: 4, color: "#475569" }}>Possible match: {suggestion}. Confirm only if it is the same item.</small>}</div>
            <div style={{ color: matched ? "#166534" : "#9a3412", fontSize: 13 }}>{matched ? (mappedName ? "Saved for this Tally company" : "Exact Tally match") : selectedMaster && !unitOk ? `Unit mismatch: invoice uses ${s.per || "unspecified"}; Tally uses ${selectedMaster.unit}. Choose an equivalent item with a compatible unit.` : tallyInventory.stock_items.length ? "No safe match yet. Choose once to remember it." : "No stock items were returned by Tally. Check that Tally is connected to the expected company."}</div>
            {!matched && !sameNameExists && <div style={{ gridColumn: "1 / -1", padding: 12, border: "1px solid #e2e8f0", borderRadius: 8, background: "#fff" }}>
              <strong style={{ display: "block", marginBottom: 5 }}>Create missing item in Tally</strong>
              <p style={{ margin: "0 0 10px", color: "#475569", lineHeight: 1.45 }}>Only create this after confirming that none of the listed Tally items is equivalent. Confirm the source item and invoice unit below, then choose its Tally stock group. Primary is Tally's built-in root for items without a custom group. If this unit is not already in Tally, Clearbook will create that exact simple unit as part of this action.</p>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(190px,1fr))", gap: 10, alignItems: "end" }}>
                <label>Stock item name<input style={{ ...input, background: "#f8fafc" }} value={s.name} readOnly /></label>
                <label>Invoice unit<input style={{ ...input, background: "#f8fafc" }} value={s.per} readOnly /></label>
                <label>Tally stock group<select style={input} value={setup.parent_group} disabled={!editable || mappingBusy || !tallyInventory.stock_groups?.length} onChange={e => setStockSetup(previous => ({ ...previous, [i]: { ...setup, parent_group: e.target.value } }))}><option value="">Choose a stock group…</option>{(tallyInventory.stock_groups || []).map((group: string) => <option key={group} value={group}>{group === "Primary" ? "Primary (Tally built-in root)" : group}</option>)}</select></label>
                <button type="button" style={primaryButton} disabled={!editable || mappingBusy || !setup.parent_group || !s.name || !s.per || !tallyInventory.company_guid || !tallyInventory.stock_groups?.length} onClick={() => void createStockMaster(i)}>{mappingBusy ? "Creating and verifying…" : "Create and verify in Tally"}</button>
              </div>
              {!tallyInventory.stock_groups?.length && <p role="status" style={{ margin: "8px 0 0", color: "#9a3412" }}>{tallyInventory.master_warnings?.find((warning: string) => warning.toLowerCase().includes("stock groups")) || "No stock groups were returned for this Tally company."} Clearbook will not guess a group. Refresh inventory; if the company has no stock groups, create the appropriate group in Tally first.</p>}
              {!s.per && <p role="status" style={{ margin: "8px 0 0", color: "#9a3412" }}>The invoice has no unit for this item. Add or correct the unit in the source invoice details before creating the Tally item.</p>}
            </div>}
          </div>;
        })}
        {inventoryNotice && <p role="status" style={{ margin: "10px 0 0", color: "#166534" }}>{inventoryNotice}</p>}
        {!stock.length && <p style={{ margin: 0, color: "#64748b" }}>No invoice stock lines need matching.</p>}
      </div>}
      {!purchase && mode === "item_invoice" && dispatch.length > 0 && <div style={{ marginTop: 14, padding: 14, border: `1px solid ${supportingNotesMatched ? "#a7f3d0" : "#bfdbfe"}`, borderRadius: 9, background: supportingNotesMatched ? "#ecfdf5" : "#eff6ff" }}>
        <strong style={{ color: supportingNotesMatched ? "#166534" : "#1e3a8a" }}>{supportingNotesMatched ? "Supporting documents matched" : "Supporting documents needed"}</strong>
        <p style={{ margin: "6px 0 10px", color: "#334155", lineHeight: 1.5 }}>{supportingNotesMatched ? "Clearbook matched the delivery notes and filled the movement allocations from their extracted quantities, godown and batch. Review the movement details before saving or approval." : "Upload the delivery note files referenced by this invoice. Clearbook will extract the per-note item quantities, delivery details, godown and batch, then match totals to the invoice. It will stop for review if any detail is missing or inconsistent."}</p>
        <p style={{ margin: "0 0 10px", color: "#334155" }}>{supportingNotesMatched ? "Matched delivery notes: " : "Expected delivery notes: "}{dispatch.map((d, i) => d.delivery_note_no || `Delivery ${i + 1}`).join(", ")}</p>
        {!supportingNotesMatched && <>
          <input ref={supportingFilesRef} type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp" disabled={!editable || dirty || supportingUploadBusy || busy} onChange={e => void uploadSupportingDocuments(e.target.files)} style={{ display: "none" }} />
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            <button type="button" style={primaryButton} disabled={!editable || dirty || supportingUploadBusy || busy} onClick={() => supportingFilesRef.current?.click()}>{supportingUploadBusy ? "Processing documents…" : "Upload delivery notes"}</button>
            <button type="button" style={button} disabled={!editable || allocating || dirty || busy} onClick={() => void fillDeliveryQuantities()}>{allocating ? "Checking documents…" : "Match already uploaded notes"}</button>
          </div>
          {allocationMessage && <p role="status" style={{ margin: "9px 0 0", color: allocationMessage.includes("filled") || allocationMessage.includes("matched") ? "#166534" : "#334155", lineHeight: 1.5 }}>{allocationMessage}</p>}
        </>}
      </div>}
      {logisticsMode === "linked_notes" && dispatch.length > 1 && dispatch.every(d => d.allocations.length > 0) && <p style={{ padding: 12, borderRadius: 8, background: "#eff6ff", color: "#1d4ed8", lineHeight: 1.5 }}>Delivery quantities were filled from matching source notes. Review the movement quantities and dispatch details before saving.</p>}
      {mode === "item_invoice" && !purchase && dispatch.length === 1 && dispatch.every(d => d.allocations.length === 0) && <div style={{ marginTop: 12 }}><button type="button" style={primaryButton} disabled={!editable || dirty || allocating || busy} onClick={() => void fillDeliveryQuantities()}>{allocating ? "Finding source notes…" : "Match uploaded delivery note"}</button><p role="status" style={{ color: allocationMessage.startsWith("Delivery quantities") ? "#166534" : "#6b7280", lineHeight: 1.5, margin: "8px 0" }}>{allocationMessage || "Clearbook reads the uploaded delivery note and fills its quantities, godown and batch. It will stop if source details are missing or totals do not match."}</p></div>}
      <p style={{ color: "#6b7280", lineHeight: 1.5 }}>{logisticsMode === "linked_notes" ? "Each delivery or receipt will be posted and checked in Tally before the invoice. Review the source-matched quantities and godown for each movement; Clearbook will prevent the invoice from moving stock a second time." : "Choose this only when the document contains references without separate stock movements. Multiple deliveries require linked notes."}</p>
      <div style={{ display: "grid", gap: 12 }}>{dispatch.map((d, i) => <details key={i} open={dispatch.length === 1} style={{ border: "1px solid #e5e7eb", borderRadius: 9, padding: "12px 14px", background: "#fff" }}><summary style={{ cursor: "pointer", fontWeight: 700, color: "#374151" }}>{purchase ? "Receipt" : "Delivery"} {i + 1}{d.delivery_note_no ? ` · ${d.delivery_note_no}` : ""}{d.date ? ` · ${d.date}` : ""}</summary><div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(190px,1fr))", gap: 12, marginTop: 14 }}>{(Object.keys(emptyDispatchFields) as (keyof typeof emptyDispatchFields)[]).map(k => <label key={k} style={{ display: "block", fontWeight: 500, color: "#4b5563" }}>{dispatchLabels[k]}<input style={input} type={k === "date" || k === "bill_of_lading_date" ? "date" : "text"} value={d[k] || ""} onChange={e => setDispatch(dispatch.map((r, n) => n === i ? { ...r, [k]: e.target.value } : r))} /></label>)}</div>
        {logisticsMode === "linked_notes" && <div style={{ marginTop: 16, paddingTop: 14, borderTop: "1px solid #eef0f3" }}><h4 style={{ margin: "0 0 10px" }}>Stock in this movement</h4>{d.allocations.map((a, j) => <div key={j} style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(170px,1fr))", gap: 10, alignItems: "end", marginBottom: 10 }}>
          <label>Invoice line<select style={input} value={a.stock_line_index} onChange={e => { setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: r.allocations.map((x, k) => k === j ? { ...x, stock_line_index: Number(e.target.value) } : x) } : r)); setDirty(true); }} >{stock.map((s, n) => <option key={n} value={n}>{n + 1}. {s.name} ({s.quantity} {s.per})</option>)}</select></label>
          {(["quantity", "godown", "batch"] as const).map(k => { const itemName = stock[a.stock_line_index]?.name || ""; const itemMap = tallyInventory?.mappings?.stock_items?.[inventoryMappingKey(itemName)]; const tallyItemName = (typeof itemMap === "string" ? itemMap : itemMap?.name) || tallyInventory?.stock_items?.find((row: any) => inventoryMappingKey(row.name) === inventoryMappingKey(itemName))?.name || itemName; const sourceBatchKey = `${inventoryMappingKey(itemName)}::${inventoryMappingKey(a.batch)}`; const canonicalBatchKey = `${inventoryMappingKey(tallyItemName)}::${inventoryMappingKey(a.batch)}`; const mappedGodown = tallyInventory?.mappings?.godowns?.[inventoryMappingKey(a.godown)] || a.godown; const mappedBatch = tallyInventory?.mappings?.batches?.[sourceBatchKey] || tallyInventory?.mappings?.batches?.[canonicalBatchKey] || a.batch; const itemBatches = tallyInventory?.batches?.[tallyItemName] || []; const suggestion = k === "godown" && tallyInventory && !tallyInventory.godowns.includes(mappedGodown) ? suggestGodown(a.godown, tallyInventory.godowns) : null; const firstSourceOccurrence = !dispatch.slice(0, i).some(note => note.allocations.some(allocation => inventoryMappingKey(allocation.godown) === inventoryMappingKey(a.godown))) && !d.allocations.slice(0, j).some(allocation => inventoryMappingKey(allocation.godown) === inventoryMappingKey(a.godown)); if (k === "godown" && tallyInventory) return <div key={k}><label style={{ display: "block" }}>Tally godown<select style={input} value={tallyInventory.godowns.includes(mappedGodown) ? mappedGodown : ""} onChange={e => { e.stopPropagation(); void chooseGodown(a.godown, e.target.value); }}><option value="">Choose a Tally godown…</option>{mappedGodown && !tallyInventory.godowns.includes(mappedGodown) && <option value={mappedGodown} disabled>{mappedGodown} (not in Tally)</option>}{tallyInventory.godowns.map((name: string) => <option key={name} value={name}>{name}</option>)}</select></label>{suggestion && firstSourceOccurrence && <div style={{ marginTop: 6 }}><p style={{ margin: "0 0 5px", color: "#475569", fontSize: 13 }}>Possible match for “{a.godown}”</p><button type="button" style={button} disabled={!editable || busy || mappingBusy} onClick={() => void chooseGodown(a.godown, suggestion)}>Use “{suggestion}” and remember</button></div>}</div>; return <label key={k}>{k === "quantity" ? "Movement quantity" : "Tally batch"}{k === "batch" && itemBatches.length ? <select style={input} value={itemBatches.includes(mappedBatch) ? mappedBatch : ""} onChange={e => { e.stopPropagation(); void chooseBatch(a.stock_line_index, a.batch, e.target.value); }}><option value="">Choose a Tally batch…</option>{mappedBatch && !itemBatches.includes(mappedBatch) && <option value={mappedBatch} disabled>{mappedBatch} (not in Tally)</option>}{itemBatches.map((name: string) => <option key={name} value={name}>{name}</option>)}</select> : <input style={input} type={k === "quantity" ? "number" : "text"} min="0.000001" step="0.000001" value={a[k]} onChange={e => setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: r.allocations.map((x, m) => m === j ? { ...x, [k]: e.target.value } : x) } : r))} />}</label>; })}
          <button type="button" style={dangerButton} onClick={() => { setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: r.allocations.filter((_, m) => m !== j) } : r)); setDirty(true); }}>Remove allocation</button>
        </div>)}<button type="button" style={button} disabled={!stock.length} onClick={() => { setDispatch(dispatch.map((r, n) => n === i ? { ...r, allocations: [...r.allocations, { stock_line_index: 0, quantity: "", godown: "", batch: "" }] } : r)); setDirty(true); }}>Allocate stock line</button></div>}
        <div style={{ marginTop: 14 }}><button type="button" style={dangerButton} onClick={() => { setDispatch(dispatch.filter((_, n) => n !== i)); setDirty(true); }}>Remove note</button></div></details>)}</div>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 14 }}><button type="button" style={button} onClick={() => { setDispatch([...dispatch, { ...emptyDispatch, allocations: [] }]); setDirty(true); }}>Add {purchase ? "receipt" : "delivery"} note</button><button type="button" style={dirty ? primaryButton : { ...primaryButton, background: "#e5e7eb", borderColor: "#e5e7eb", color: "#6b7280", cursor: "default" }} disabled={!dirty || busy} title={dirty ? "Save your invoice detail changes" : "These invoice details are already saved"} onClick={save}>{busy ? "Saving…" : dirty ? "Save invoice details" : "Invoice details saved"}</button></div>{dirty && <p role="status" style={{ color: "#b45309", marginTop: 10 }}>Unsaved changes. Save before approval.</p>}
    </fieldset>
    {logisticsMode === "linked_notes" && <><button type="button" style={{ ...button, marginTop: 14 }} disabled={dirty || busy} onClick={async () => {
      setBusy(true); setError(""); try {
        const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"}/api/v1/vouchers/${voucher.id}/logistics-plan?check_tally=true`, { headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` } });
        const result = await response.json(); if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail)); setPlan(result); if (result.tally_inventory) setTallyInventory(result.tally_inventory);
      } catch (e) { setError(e instanceof Error ? e.message : "Could not load movement plan"); } finally { setBusy(false); }
    }}>Check Tally &amp; review saved plan</button>{plan && <div><p role="status">{plan.tally_readiness?.ready ? "Tally tracking, godowns and stock units checked. The normal review and approval steps are still required." : plan.tally_readiness?.reason || plan.requirements}</p>{plan.notes.map((n: any) => <div key={n.remote_id}><strong>{n.voucher_type} {n.number} — {n.details.date}</strong><p>Tracking reference: {n.tracking_number}</p><ul>{n.items.map((item: any) => <li key={item.stock_line_index}>{item.name}: {item.quantity} {item.per}; godown {item.godown}; batch {item.batch}</li>)}</ul></div>)}</div>}</>}
    {voucher.tally_linked_posting && <div style={{ marginTop: 16 }}><h3>Linked posting progress</h3><p>{voucher.tally_linked_posting.cancelled_at ? "Linked records were checked as cancelled." : voucher.tally_linked_posting.verified && ["synced_to_tally", "posted_to_tally"].includes(voucher.raw_status || voucher.status) ? "All notes and the invoice passed read-back and stock continuity checks." : "Posting is incomplete. Keep this invoice and recover its existing records."}</p><table style={{ width: "100%" }}><thead><tr><th>Record</th><th>Date</th><th>Status</th><th>Review needed</th></tr></thead><tbody>{Object.entries(voucher.tally_linked_posting.steps || {}).map(([id, s]: [string, any]) => <tr key={id}><td>{s.kind} {s.number}</td><td>{s.date}</td><td>{s.state.replaceAll("_", " ")}</td><td>{s.last_error || "—"}</td></tr>)}</tbody></table><p>To replace this invoice after a partial posting, first cancel every created note and the invoice in Tally. Clearbook checks their cancellation before allowing a replacement.</p></div>}
  </section>;
}
