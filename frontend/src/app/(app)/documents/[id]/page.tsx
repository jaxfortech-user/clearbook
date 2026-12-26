"use client";



import { useEffect, useState, Suspense } from "react";
import { useRouter, useParams } from "next/navigation";
import { Topbar, WorkspaceLoading } from "@/components/layout/topbar";
import { DocumentPartyReview } from "@/components/document-party-review";
import {InventoryOperationReview} from "@/components/inventory-operation-review";
import { AdvancedAccountingReview, BundleReview } from "@/components/advanced-accounting-review";
import { paymentDocumentSide } from "@/lib/payment-document-side";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  ArrowLeft, FileText, CheckCircle, AlertCircle, Clock,
  ChevronRight, Loader2, Eye, FilePlus, ThumbsUp, Trash2, RefreshCw
} from "lucide-react";

// ─── Types ──────────────────────────────────────────────────────────────────

interface LineItem {
  date?: string;
  description?: string;
  amount?: number | string;
  debit?: number | string | null;
  credit?: number | string | null;
  balance?: number | string;
  reference?: string;
  [key: string]: unknown;
}

interface JournalEntry {
  ledger_name?: string;
  debit?: number | string | null;
  credit?: number | string | null;
  notes?: string | null;
}

import FieldChecks, {type Report} from "./FieldChecks";

interface ExtractedData {
  intelligence?: Report;
  verified_declared_side?: string;
  invoice_direction_review?: string;
  document_type?: string;
  vendor_name?: string;
  vendor_trn?: string;
  client_name?: string;
  invoice_number?: string;
  invoice_date?: string;
  due_date?: string;
  total_amount?: number | string;
  vat_amount?: number | string;
  net_amount?: number | string;
  currency?: string;
  bank_name?: string;
  account_number?: string;
  account_holder?: string;
  opening_balance?: number | string;
  closing_balance?: number | string;
  period_start?: string;
  period_end?: string;
  line_items?: LineItem[];
  journal_entries?: JournalEntry[];
  transactions?: LineItem[];
  notes?: string;
  raw_text?: string;
  [key: string]: unknown;
}

interface DocumentDetail {
  id: string;
  file_name?: string;
  name?: string;
  document_type?: string;
  type?: string;
  status: string;
  can_correct?: boolean;
  inventory_protected?: boolean;
  accounting_review?: {terms?:Record<string,unknown>;reviewed_by?:string;reviewed_at?:string};
  updated_at?: string;
  declared_side?: string | null;
  confidence_score?: number;
  confidence?: number;
  client_id?: string;
  source_document_id?: string | null;
  created_at?: string;
  retention_until?: string;
  legal_hold?: boolean;
  legal_hold_reason?: string | null;
  uploaded?: string;
  extracted_data?: ExtractedData;
  file_url?: string;
  learning_allowed?: boolean;
}

interface VoucherCreated {
  id: string;
  voucher_number?: string;
  status: string;
}

// ─── Helpers ─────────────────────────────────────────────────────────────────

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

async function fetchJson<T>(url: string, opts?: RequestInit): Promise<T> {
  const token = typeof window !== "undefined" ? localStorage.getItem("clearbook_token") : null;
  const r = await fetch(url, {
    ...opts,
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(opts?.headers ?? {}),
    },
  });
  if (!r.ok) {
    const text = await r.text().catch(() => "");
    throw new Error(`${r.status}: ${text || r.statusText}`);
  }
  return r.json() as Promise<T>;
}

function fmt(val: unknown): string {
  if (val == null || val === "") return "—";
  if (typeof val === "number") return val.toLocaleString();
  return String(val);
}

function statusVariant(s: string): "success" | "warning" | "default" {
  if (["verified", "extracted", "voucher_created", "approved"].includes(s)) return "success";
  if (["processing", "needs_review", "review", "pending_approval"].includes(s)) return "warning";
  return "default";
}

// ─── Sub-components ──────────────────────────────────────────────────────────

function FieldRow({ label, value }: { label: string; value: unknown }) {
  return (
    <div style={{ display: "flex", padding: "8px 0", borderBottom: "1px solid #f5f5f5" }}>
      <span style={{ width: "180px", flexShrink: 0, fontSize: "12px", color: "#5a6b89", fontWeight: 500 }}>{label}</span>
      <span style={{ fontSize: "13px", color: "#192952", fontWeight: 500 }}>{fmt(value)}</span>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", overflow: "hidden", boxShadow: "0 1px 3px rgba(0,0,0,0.05)" }}>
      <div style={{ padding: "12px 20px", borderBottom: "1px solid #e3e8f2", background: "#f3f5fa" }}>
        <span style={{ fontSize: "12px", fontWeight: 600, color: "#525252", textTransform: "uppercase", letterSpacing: "0.06em" }}>{title}</span>
      </div>
      <div style={{ padding: "4px 20px 12px" }}>
        {children}
      </div>
    </div>
  );
}

function LineItemsTable({ items }: { items: LineItem[] }) {
  if (!items?.length) return <p style={{ fontSize: "12px", color: "#5a6b89", padding: "12px 0" }}>No line items</p>;

  const keys = Array.from(new Set(items.flatMap(i => Object.keys(i)))).filter(k => k !== "reference");

  return (
    <div style={{ overflowX: "auto", marginTop: "8px" }}>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "12px" }}>
        <thead>
          <tr style={{ background: "#f3f5fa" }}>
            {keys.map(k => (
              <th key={k} style={{ padding: "8px 10px", textAlign: "left", fontWeight: 600, color: "#5a6b89", textTransform: "capitalize", borderBottom: "1px solid #e3e8f2", whiteSpace: "nowrap" }}>
                {k.replace(/_/g, " ")}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((item, i) => (
            <tr key={i} style={{ borderBottom: "1px solid #f5f5f5" }}>
              {keys.map(k => (
                <td key={k} style={{ padding: "8px 10px", color: "#192952" }}>{fmt(item[k])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ─── Main Page ────────────────────────────────────────────────────────────────

function DocumentDetailPage() {
  const router = useRouter();
  const params = useParams();
  const id = params?.id as string;

  const [doc, setDoc] = useState<DocumentDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [declaredSide, setDeclaredSide] = useState<string>("");
  const [savingSide, setSavingSide] = useState(false);
  const [sideError, setSideError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [draftLines,setDraftLines]=useState<LineItem[]>([]);
  const [draftJournalEntries,setDraftJournalEntries]=useState<JournalEntry[]>([]);
  const [draftNoteRefs,setDraftNoteRefs]=useState({delivery_notes:'',receipt_notes:''});
  const [savingFields, setSavingFields] = useState(false);
  const [fieldsError, setFieldsError] = useState<string | null>(null);
  const [voucher, setVoucher] = useState<VoucherCreated | null>(null);
  const [createError, setCreateError] = useState<string | null>(null);
  const [clients, setClients] = useState<{ id: string; name: string }[]>([]);
  const [assigningClient, setAssigningClient] = useState(false);
  const [showClientPicker, setShowClientPicker] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [reextracting, setReextracting] = useState(false);
  const [expenseLedger, setExpenseLedger] = useState("");
  const [savingLedger, setSavingLedger] = useState(false);
  const [ledgerError, setLedgerError] = useState<string | null>(null);
  const [ledgerSaved, setLedgerSaved] = useState(false);
  const [confirmBankCharges, setConfirmBankCharges] = useState(false);
  const [linkedVouchers, setLinkedVouchers] = useState<any[]>([]);
  const [purchaseOrders, setPurchaseOrders] = useState<any[]>([]);
  const [logisticsInvoiceId, setLogisticsInvoiceId] = useState("");
  const [logisticsOrderId, setLogisticsOrderId] = useState("");
  const [savingLogistics, setSavingLogistics] = useState(false);
  const [logisticsMessage, setLogisticsMessage] = useState("");

  useEffect(() => {
    fetchJson<{ id: string; name: string }[]>(`${API}/api/v1/clients/`)
      .then(setClients).catch(() => {});
  }, []);

  const handleAssignClient = async (clientId: string) => {
    if (!doc) return;
    setAssigningClient(true);
    try {
      await fetchJson(`${API}/api/v1/documents/${doc.id}/assign-client`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_id: clientId }),
      });
      const updated = await fetchJson<DocumentDetail>(`${API}/api/v1/documents/${doc.id}`);
      setDoc(updated);
      setDeclaredSide(updated.extracted_data?.verified_declared_side || updated.declared_side || "");
      setShowClientPicker(false);
    } catch (e: unknown) {
      alert("Failed to assign client: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setAssigningClient(false);
    }
  };

  const DOC_TYPE_TO_SIDE: Record<string, string> = {
    sales_invoice: "our_sales_invoice",
    purchase_invoice: "supplier_invoice",
    tax_invoice: "our_sales_invoice",
    receipt: "our_receipt_voucher",
    payment_receipt: "our_receipt_voucher",
    payment: "our_payment_voucher",
    cash_payment: "cash_payment_voucher",
    bank_statement: "bank_charges_voucher",
    bank_charges: "bank_charges_voucher",
    bank_interest: "bank_interest_received_voucher",
    contra_voucher: "contra_voucher",
    contra: "contra_voucher",
    journal: "journal_voucher",
    journal_voucher: "journal_voucher",
    opening_balance: "journal_voucher",
    delivery_note: "delivery_note",
    receipt_note: "grn",
    grn: "grn",
    purchase_order: "purchase_order",
  };

  useEffect(() => {
    if (!id) return;
    setLoading(true);
    fetchJson<DocumentDetail>(`${API}/api/v1/documents/${id}`)
      .then(d => {
        setDoc(d);
        setLoading(false);
        // Auto-suggest declared side if not yet set
        if (d.extracted_data?.verified_declared_side) {
          setDeclaredSide(d.extracted_data.verified_declared_side);
        } else if (d.extracted_data?.invoice_direction_review) {
          setDeclaredSide(d.declared_side || "");
        } else if (!d.declared_side) {
          const rawType = (d.extracted_data?.document_type || d.document_type || "").toLowerCase().replace(/[\s-]/g, "_");
          const suggested = ["payment", "payment_voucher", "cash_payment"].includes(rawType)
            ? paymentDocumentSide(rawType, d.extracted_data?.payment_method)
            : DOC_TYPE_TO_SIDE[rawType];
          if (suggested) setDeclaredSide(suggested);
        }
      })
      .catch(e => { setError(e.message); setLoading(false); });
  }, [id]);

  const handleDelete = async () => {
    if (!doc) return;
    if (!confirm("Delete this document and its voucher? This cannot be undone.")) return;
    setDeleting(true);
    try {
      await fetchJson(`${API}/api/v1/documents/${doc.id}`, { method: "DELETE" });
      router.push("/documents");
    } catch (e: unknown) {
      alert("Failed to delete: " + (e instanceof Error ? e.message : String(e)));
      setDeleting(false);
    }
  };

  const handleReextract = async () => {
    if (!doc) return;
    setReextracting(true);
    try {
      await fetchJson(`${API}/api/v1/documents/${doc.id}/extract`, { method: "POST" });
      // Poll for completion
      let attempts = 0;
      const poll = setInterval(async () => {
        attempts++;
        const updated = await fetchJson<DocumentDetail>(`${API}/api/v1/documents/${id}`);
        if (updated.status !== "uploaded" && updated.status !== "processing") {
          clearInterval(poll);
          setDoc(updated);
          if (updated.extracted_data?.verified_declared_side) {
            setDeclaredSide(updated.extracted_data.verified_declared_side);
          } else if (updated.extracted_data?.invoice_direction_review) {
            setDeclaredSide(updated.declared_side || "");
          } else if (!updated.declared_side) {
            const rawType=(updated.extracted_data?.document_type || updated.document_type || "").toLowerCase().replace(/[\s-]/g,"_");
            setDeclaredSide(["payment","payment_voucher","cash_payment"].includes(rawType)
              ? paymentDocumentSide(rawType,updated.extracted_data?.payment_method)
              : DOC_TYPE_TO_SIDE[rawType] || "");
          }
          setReextracting(false);
        }
        if (attempts > 30) { clearInterval(poll); setReextracting(false); }
      }, 2000);
    } catch (e: unknown) {
      alert("Failed to re-extract: " + (e instanceof Error ? e.message : String(e)));
      setReextracting(false);
    }
  };

  const handleCreateVoucher = async () => {
    if (!doc) return;
    setCreating(true);
    setCreateError(null);
    try {
      const v = await fetchJson<VoucherCreated>(`${API}/api/v1/documents/${doc.id}/create-voucher`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      setVoucher(v);
      // Refresh doc to reflect voucher_created status
      const updated = await fetchJson<DocumentDetail>(`${API}/api/v1/documents/${id}`);
      setDoc(updated);
    } catch (e: unknown) {
      setCreateError(e instanceof Error ? e.message : "Failed to create voucher");
    } finally {
      setCreating(false);
    }
  };

  const handleSaveLogistics = async () => {
    if (!doc?.client_id || !extracted) return;
    const side = declaredSide || doc.declared_side || "";
    const recordType = side;
    const extractedItems = (extracted.line_items || []).map(item => ({
      item_name: String(item.description || item.item_name || "").trim(),
      quantity: Number(item.quantity || item.qty || 0),
      unit: String(item.unit || item.per || "Nos").trim(),
    })).filter(item => item.item_name && item.quantity > 0);
    if (!extractedItems.length) {
      setLogisticsMessage("No item quantities were extracted. Add quantities to the document fields and try again.");
      return;
    }
    if (recordType === "delivery_note" && !logisticsInvoiceId) {
      setLogisticsMessage("Choose the sales invoice this delivery note belongs to.");
      return;
    }
    if (recordType === "grn" && (!logisticsInvoiceId || !logisticsOrderId)) {
      setLogisticsMessage("Choose both the purchase order and purchase invoice for this GRN.");
      return;
    }
    setSavingLogistics(true);
    setLogisticsMessage("");
    try {
      const payload = {
        client_id: doc.client_id,
        record_type: recordType,
        record_number: String(extracted.document_number || extracted.invoice_number || doc.file_name || doc.id),
        record_date: String(extracted.document_date || extracted.invoice_date || new Date().toISOString().slice(0, 10)).slice(0, 10),
        invoice_voucher_id: logisticsInvoiceId || undefined,
        linked_record_id: recordType === "grn" ? logisticsOrderId : undefined,
        document_id: doc.id,
        items: extractedItems,
        notes: extracted.notes || undefined,
      };
      const result = await fetchJson<{ match?: { quantities_match?: boolean } }>(`${API}/api/v1/logistics/`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      setLogisticsMessage(result.match?.quantities_match ? "Saved. Quantities match the invoice." : "Saved as a memo record. Review the quantity comparison before sign-off.");
    } catch (e: unknown) {
      setLogisticsMessage(e instanceof Error ? e.message : "Could not save the logistics record.");
    } finally {
      setSavingLogistics(false);
    }
  };

  const docName = doc?.file_name ?? doc?.name ?? "Document";
  const docType = doc?.document_type ?? doc?.type ?? "Unknown";
  const confidence = doc?.confidence_score ?? doc?.confidence ?? 0;
  const extracted = reextracting || doc?.status === "processing" ? undefined : doc?.extracted_data;
  const isManufacturing = extracted?.document_type==="manufacturing_work_order" || doc?.document_type==="manufacturing_work_order";
  const logisticsSide = ["delivery_note", "grn", "purchase_order"].includes(declaredSide || doc?.declared_side || "");
  const transactions = extracted?.transactions ?? (extracted?.line_items ?? []).map(item => {
    if (!["receipt_note", "grn", "delivery_note"].includes(String(extracted?.document_type || doc?.document_type || "").toLowerCase().replace(/[\s-]+/g, "_"))) return item;
    return { ...item, godown: item.godown || extracted?.godown, batch: item.batch || extracted?.batch };
  });
  const isJournalDocument = (extracted?.document_type || doc?.document_type || '').toLowerCase().replace(/[\s-]+/g, '_') === 'journal_voucher' || declaredSide === 'journal_voucher' || doc?.declared_side === 'journal_voucher';
  const journalRows = extracted?.journal_entries || [];
  const journalAmount = (value: number | string | null | undefined) => value == null || String(value).trim() === '' ? 0 : Number(String(value).replace(/,/g, ''));
  const journalDebitTotal = journalRows.reduce((sum, row) => sum + journalAmount(row.debit), 0);
  const journalCreditTotal = journalRows.reduce((sum, row) => sum + journalAmount(row.credit), 0);
  const journalEntriesReady = journalRows.length >= 2 && journalRows.every(row => {
    const debit = journalAmount(row.debit);
    const credit = journalAmount(row.credit);
    return Boolean(row.ledger_name?.trim()) && Number.isFinite(debit) && Number.isFinite(credit) && debit >= 0 && credit >= 0 && ((debit > 0) !== (credit > 0));
  }) && Number.isFinite(journalDebitTotal) && Number.isFinite(journalCreditTotal) && journalDebitTotal > 0 && Math.round(journalDebitTotal * 100) === Math.round(journalCreditTotal * 100);

  // Supplier key used by the backend: TRN digits when known, otherwise the normalised name.
  const supplierKey = (name: string, trn: string) => {
    const digits = trn.replace(/\D/g, "");
    return digits ? `trn:${digits}` : `name:${name.toLowerCase().split(/\s+/).filter(Boolean).join(" ")}`;
  };
  const supplierName = String(doc?.extracted_data?.vendor_name ?? "");
  const supplierTrn = String(doc?.extracted_data?.vendor_trn ?? "");
  const hasBankFeeLine = (doc?.extracted_data?.line_items || []).some(item =>
    /\b(bank service fee|bank fees?|bank charges?)\b/i.test(String(item.description || item.item_name || ""))
  );
  const bankFeeDescription = doc?.extracted_data?.line_items?.find(item =>
    /\b(bank service fee|bank fees?|bank charges?)\b/i.test(String(item.description || item.item_name || ""))
  )?.description;

  useEffect(() => {
    if (!doc?.client_id) return;
    fetchJson<any[]>(`${API}/api/v1/vouchers/?client_id=${encodeURIComponent(doc.client_id)}`)
      .then(rows => setLinkedVouchers(rows || [])).catch(() => setLinkedVouchers([]));
    fetchJson<any[]>(`${API}/api/v1/logistics/?client_id=${encodeURIComponent(doc.client_id)}`)
      .then(rows => setPurchaseOrders((rows || []).filter(row => row.record_type === "purchase_order")))
      .catch(() => setPurchaseOrders([]));
  }, [doc?.client_id]);

  // Pre-fill the saved ledger for this supplier, if one was chosen before.
  useEffect(() => {
    if (!doc?.client_id || !supplierName) return;
    fetchJson<{ vendor_key: string; expense_ledger: string }[]>(
      `${API}/api/v1/documents/vendor-defaults/${doc.client_id}`
    )
      .then(rows => {
        const key = supplierKey(supplierName, supplierTrn);
        const match = rows.find(r => r.vendor_key === key);
        setExpenseLedger(match?.expense_ledger ?? (hasBankFeeLine ? "Bank Charges" : ""));
      })
      .catch(() => setExpenseLedger(hasBankFeeLine ? "Bank Charges" : ""));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.client_id, supplierName, supplierTrn, hasBankFeeLine]);

  const handleSaveLedger = async () => {
    if (!doc?.client_id || !expenseLedger.trim()) return;
    setSavingLedger(true);
    setLedgerError(null);
    setLedgerSaved(false);
    try {
      await fetchJson(`${API}/api/v1/documents/vendor-defaults/${doc.client_id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          vendor_name: supplierName,
          vendor_trn: supplierTrn || null,
          expense_ledger: expenseLedger.trim(),
          cost_centre: null,
        }),
      });
      setLedgerSaved(true);
    } catch (e: unknown) {
      setLedgerError(e instanceof Error ? e.message : "Could not save");
    } finally {
      setSavingLedger(false);
    }
  };

  const handleCheckBankChargesLedger = async (confirmed = false) => {
    if (!doc?.id) return;
    setSavingLedger(true);
    setLedgerError(null);
    try {
      const result = await fetchJson<{ expense_ledger?: string; requires_confirmation?: boolean }>(
        `${API}/api/v1/documents/${doc.id}/create-bank-charges-ledger`,
        { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirmed }) },
      );
      if (result.requires_confirmation) {
        setConfirmBankCharges(true);
      } else {
        setExpenseLedger(result.expense_ledger || "Bank Charges");
        setLedgerSaved(true);
        setConfirmBankCharges(false);
      }
    } catch (e: unknown) {
      setLedgerError(e instanceof Error ? e.message : "Could not create or verify the ledger");
    } finally {
      setSavingLedger(false);
    }
  };

  const handleSaveSide = async () => {
    if (!doc || !declaredSide) return;
    setSavingSide(true);
    setSideError(null);
    try {
      const res = await fetchJson<{ declared_side: string }>(`${API}/api/v1/documents/${doc.id}/declared-side`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ declared_side: declaredSide }),
      });
      setDoc({ ...doc, declared_side: res.declared_side });
    } catch (e: unknown) {
      setSideError(e instanceof Error ? e.message : "Could not save");
    } finally {
      setSavingSide(false);
    }
  };

  const CORRECTABLE: { key: string; label: string }[] = [
    { key: "vendor_name", label: "Vendor name" },
    { key: "vendor_trn", label: "Vendor TRN (15 digits)" },
    { key: "buyer_name", label: "Buyer name" },
    { key: "buyer_trn", label: "Buyer TRN (15 digits)" },
    { key: "invoice_number", label: "Invoice number" },
    { key: "reference_invoice_number", label: "Original invoice reference (credit/debit note)" },
    { key: "related_invoice_number", label: "Related invoice reference (supporting note)" },
    { key: "invoice_date", label: "Invoice date (YYYY-MM-DD)" },
    { key: "due_date", label: "Due date (YYYY-MM-DD)" },
    { key: "currency", label: "Currency code" },
    { key: "vat_rate", label: "VAT rate (%)" },
    { key: "subtotal", label: "Subtotal (AED)" },
    { key: "vat_amount", label: "VAT amount (AED)" },
    { key: "total_amount", label: "Total amount (AED)" },
  ];

  const startEditing = () => {
    const current = (doc?.extracted_data ?? {}) as Record<string, unknown>;
    const d: Record<string, string> = {};
    for (const f of CORRECTABLE) {
      const v = current[f.key] ?? (f.key==='invoice_number'?current.document_number:f.key==='invoice_date'?current.document_date:undefined);
      d[f.key] = v == null ? "" : String(v);
    }
    setDraft(d);
    setDraftLines(((doc?.extracted_data?.line_items)||[]).map(line=>({...line})));
    setDraftJournalEntries(((doc?.extracted_data?.journal_entries)||[]).map(line=>({...line})));
    const refs=(key:string)=>(Array.isArray(current[key])?current[key] as Record<string,unknown>[]:[]).map(note=>String(note.delivery_note_no||note.receipt_note_no||note.number||'')).filter(Boolean).join('\n');
    setDraftNoteRefs({delivery_notes:refs('delivery_notes'),receipt_notes:refs('receipt_notes')});
    setFieldsError(null);
    setEditing(true);
  };

  const handleSaveFields = async () => {
    if (!doc) return;
    setSavingFields(true);
    setFieldsError(null);
    try {
      const notes=(field:'delivery_notes'|'receipt_notes')=>draftNoteRefs[field].split(/\r?\n/).map(no=>no.trim()).filter(Boolean).map(number=>{
        const existing=(Array.isArray(doc.extracted_data?.[field])?doc.extracted_data[field] as Record<string,unknown>[]:[]).find(note=>String(note.delivery_note_no||note.receipt_note_no||note.number||'').toLowerCase()===number.toLowerCase());
        return existing||{[field==='delivery_notes'?'delivery_note_no':'receipt_note_no']:number};
      });
      await fetchJson(`${API}/api/v1/documents/${doc.id}/corrections`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fields: {...draft,line_items:draftLines,...(isJournalDocument?{journal_entries:draftJournalEntries}:{}),delivery_notes:notes('delivery_notes'),receipt_notes:notes('receipt_notes')},expected_updated_at:doc.updated_at }),
      });
      const updated = await fetchJson<DocumentDetail>(`${API}/api/v1/documents/${doc.id}`);
      setDoc(updated);
      setEditing(false);
    } catch (e: unknown) {
      setFieldsError(e instanceof Error ? e.message : "Could not save corrections");
    } finally {
      setSavingFields(false);
    }
  };

  const canCreateVoucher = doc && doc.client_id && !isManufacturing && !doc.inventory_protected && !["voucher_created", "approved"].includes(doc.status) && ["extracted", "needs_review", "verified"].includes(doc.status);
  const noClientWarning = doc && !doc.client_id && ["extracted", "needs_review", "verified"].includes(doc.status);

  // ── render ─────────────────────────────────────────────────────────────────

  if (loading) {
    return (
      <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
        <Topbar title="Document" subtitle="Loading…" />
        <div style={{ display: "flex", alignItems: "center", justifyContent: "center", padding: "80px 20px", gap: "12px" }}>
          <Loader2 size={18} color="#2f52c4" style={{ animation: "spin 0.7s linear infinite" }} />
          <span style={{ fontSize: "14px", color: "#5a6b89" }}>Loading document…</span>
        </div>
        <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
      </div>
    );
  }

  if (error || !doc) {
    return (
      <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
        <Topbar title="Document" subtitle="Error" />
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", padding: "80px 20px", gap: "12px" }}>
          <AlertCircle size={24} color="#ef4444" />
          <span style={{ fontSize: "14px", color: "#525252" }}>{error ?? "Document not found"}</span>
          <Button variant="outline" size="sm" onClick={() => router.back()}>Go back</Button>
        </div>
      </div>
    );
  }

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      {doc.source_document_id && <p className="p-3">This document uses shared evidence. <a className="underline" href={`/documents/${doc.source_document_id}`}>Open the original to correct it</a>, then refresh the Tally workspace.</p>}
      <Topbar
        title={docName}
        subtitle={docType.replace(/_/g, " ")}
        actions={
          <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px", alignItems: "center" }}>
            {doc.file_url && (
              <Button variant="outline" size="sm" onClick={() => window.open(doc.file_url, "_blank")}
                style={{ display: "flex", gap: "5px", alignItems: "center" }}>
                <Eye size={12} /> Preview
              </Button>
            )}
            <Button
              variant="outline" size="sm"
              disabled={reextracting || doc.inventory_protected}
              onClick={handleReextract}
              style={{ display: "flex", gap: "5px", alignItems: "center" }}
            >
              {reextracting ? <Loader2 size={12} style={{ animation: "spin 0.7s linear infinite" }} /> : <RefreshCw size={12} />}
              {reextracting ? "Extracting…" : "Re-extract"}
            </Button>
            <Button
              variant="outline" size="sm"
              disabled={deleting || doc.inventory_protected}
              onClick={handleDelete}
              style={{ display: "flex", gap: "5px", alignItems: "center", color: "#ef4444", borderColor: "#fecaca" }}
            >
              {deleting ? <Loader2 size={12} style={{ animation: "spin 0.7s linear infinite" }} /> : <Trash2 size={12} />}
              {deleting ? "Deleting…" : "Delete"}
            </Button>
            {noClientWarning && (
              <Button size="sm" variant="outline" onClick={() => setShowClientPicker(true)} style={{ display: "flex", gap: "5px", alignItems: "center" }}>
                <FilePlus size={12} /> Assign Client
              </Button>
            )}
            {canCreateVoucher && (
              <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "6px", alignItems: "center" }}>
                <select
                  value={declaredSide || doc?.declared_side || ""}
                  onChange={e => setDeclaredSide(e.target.value)}
                  title="Choose how this document should be treated when creating a voucher."
                  style={{ height: "32px", width: "190px", minWidth: 0, flex: "0 0 190px", border: "1px solid #e5e5e5", borderRadius: "8px", padding: "0 8px", fontSize: "13px", background: "#ffffff" }}
                >
                  <option value="">This document is…</option>
                  <option value="our_sales_invoice">Our sales invoice</option>
                  <option value="supplier_invoice">Supplier invoice</option>
                  <option value="our_credit_note">Our credit note (to customer)</option>
                  <option value="supplier_credit_note">Supplier credit note</option>
                  <option value="our_receipt_voucher">Receipt (customer paid us)</option>
                  <option value="our_payment_voucher">Payment voucher (we paid, via bank)</option>
                  <option value="cash_payment_voucher">Cash payment voucher (we paid, cash)</option>
                  <option value="delivery_note">Delivery note (memo only)</option>
                  <option value="purchase_order">Purchase order (memo only)</option>
                  <option value="grn">Goods received note (memo only)</option>
                  <option value="bank_charges_voucher">Bank charges from statement</option>
                  <option value="bank_interest_received_voucher">Bank interest received</option>
                  <option value="contra_voucher">Contra voucher (bank/cash transfer)</option>
                  <option value="journal_voucher">Journal voucher (opening balance / VAT settlement / depreciation / stock)</option>
                </select>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={savingSide || !declaredSide || declaredSide === doc?.declared_side}
                  onClick={handleSaveSide}
                >
                  {savingSide ? "Saving…" : "Save"}
                </Button>
                {sideError && <span style={{ fontSize: "12px", color: "#ef4444" }}>{sideError}</span>}
              </div>
            )}
            {canCreateVoucher && !logisticsSide && (
              <>
                {isJournalDocument && !journalEntriesReady && <span role="alert" style={{ maxWidth: 320, fontSize: 12, color: "#b45309" }}>Journal debit and credit rows must be extracted and balanced before creating this voucher.</span>}
                <Button
                  size="sm"
                  disabled={creating || !doc?.declared_side || Boolean(declaredSide && declaredSide !== doc.declared_side) || (isJournalDocument && !journalEntriesReady)}
                  onClick={handleCreateVoucher}
                  style={{ display: "flex", gap: "5px", alignItems: "center", flexShrink: 0 }}
                >
                  {creating ? <Loader2 size={12} style={{ animation: "spin 0.7s linear infinite" }} /> : <FilePlus size={12} />}
                  {creating ? "Creating…" : "Create Voucher"}
                </Button>
              </>
            )}
            {canCreateVoucher && doc?.declared_side === "supplier_invoice" && supplierName && (
              <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "6px", alignItems: "center" }}>
                <input
                  value={expenseLedger}
                  onChange={e => { setExpenseLedger(e.target.value); setLedgerSaved(false); }}
                  placeholder={hasBankFeeLine ? "Suggested: Bank Charges" : "Expense ledger for this supplier"}
                  title={hasBankFeeLine ? "Suggested from the bank service fee line. Confirm it exists in Tally before creating the voucher." : "Tally expense ledger used for this supplier's invoices. Saved once, reused next time."}
                  style={{ height: "32px", border: "1px solid #e5e5e5", borderRadius: "8px", padding: "0 8px", fontSize: "13px", width: "240px", background: "#ffffff" }}
                />
                {hasBankFeeLine && <span style={{ fontSize: "12px", color: "#64748b" }}>Suggested from “{bankFeeDescription || "Bank Service Fee"}”.</span>}
                <Button
                  size="sm"
                  variant="outline"
                  disabled={savingLedger || !expenseLedger.trim()}
                  onClick={handleSaveLedger}
                >
                  {savingLedger ? "Saving…" : ledgerSaved ? "Saved" : "Save ledger"}
                </Button>
                {ledgerError && <span style={{ fontSize: "12px", color: "#ef4444" }}>{ledgerError}</span>}
                {expenseLedger.trim().toLowerCase() === "bank charges" && !ledgerSaved && !confirmBankCharges && (
                  <Button size="sm" variant="outline" disabled={savingLedger}
                    onClick={() => handleCheckBankChargesLedger(false)}>
                    {savingLedger ? "Checking Tally…" : "Check Bank Charges in Tally"}
                  </Button>
                )}
                {confirmBankCharges && (
                  <div style={{ display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap", width: "100%" }}>
                    <span style={{ fontSize: "12px", color: "#92400e" }}>
                      Confirm: create <strong>Bank Charges</strong> under <strong>Indirect Expenses</strong> in the connected Tally company and save it for this supplier?
                    </span>
                    <Button size="sm" disabled={savingLedger} onClick={() => handleCheckBankChargesLedger(true)}>
                      {savingLedger ? "Checking Tally…" : "Confirm and create"}
                    </Button>
                    <Button size="sm" variant="outline" disabled={savingLedger}
                      onClick={() => setConfirmBankCharges(false)}>Cancel</Button>
                  </div>
                )}
              </div>
            )}
            {voucher && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => router.push(`/vouchers/${voucher.id}`)}
                style={{ display: "flex", gap: "5px", alignItems: "center" }}
              >
                <ChevronRight size={12} /> View Voucher
              </Button>
            )}
          </div>
        }
      />

      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: "16px", maxWidth: "900px" }}>

        {/* Back */}
        <button
          onClick={() => router.back()}
          style={{ flexWrap: "wrap", maxWidth: "100%",  display: "flex", alignItems: "center", gap: "5px", background: "none", border: "none", cursor: "pointer", fontSize: "12px", color: "#5a6b89", padding: 0, width: "fit-content" }}
          onMouseEnter={e => (e.currentTarget.style.color = "#525252")}
          onMouseLeave={e => (e.currentTarget.style.color = "#5a6b89")}
        >
          <ArrowLeft size={12} /> Back to Documents
        </button>

        {canCreateVoucher && logisticsSide && (
          <Section title="Save memo logistics record">
            <p style={{ fontSize: "12px", color: "#737373", margin: "8px 0 12px" }}>
              Purchase orders, delivery notes and GRNs are stored for matching and do not post accounting or stock movements.
            </p>
            <div style={{ display: "flex", gap: "8px", flexWrap: "wrap", alignItems: "center" }}>
              {logisticsSide && (declaredSide || doc?.declared_side) !== "purchase_order" && (
                <select value={logisticsInvoiceId} onChange={e => setLogisticsInvoiceId(e.target.value)}
                  style={{ height: "34px", minWidth: "250px", border: "1px solid #e5e5e5", borderRadius: "7px", padding: "0 8px" }}>
                  <option value="">Link to invoice…</option>
                  {linkedVouchers.filter(v => (v.voucher_type || "").toLowerCase() === ((declaredSide || doc?.declared_side) === "delivery_note" ? "sales" : "purchase"))
                    .map(v => <option key={v.id} value={v.id}>{v.voucher_number || v.reference_number || v.id} · {v.party_name || ""} · {v.amount}</option>)}
                </select>
              )}
              {(declaredSide || doc?.declared_side) === "grn" && (
                <select value={logisticsOrderId} onChange={e => setLogisticsOrderId(e.target.value)}
                  style={{ height: "34px", minWidth: "250px", border: "1px solid #e5e5e5", borderRadius: "7px", padding: "0 8px" }}>
                  <option value="">Link to purchase order…</option>
                  {purchaseOrders.map(row => <option key={row.id} value={row.id}>{row.record_number}</option>)}
                </select>
              )}
              <Button size="sm" variant="outline" disabled={savingLogistics || !extracted} onClick={handleSaveLogistics}>
                {savingLogistics ? "Saving…" : "Save memo record"}
              </Button>
              {logisticsMessage && <span style={{ fontSize: "12px", color: logisticsMessage.startsWith("Saved") ? "#059669" : "#b45309" }}>{logisticsMessage}</span>}
            </div>
          </Section>
        )}

        {/* Success banner */}
        {voucher && (
          <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "12px 16px", background: "#f0fdf4", border: "1px solid #bbf7d0", borderRadius: "10px", display: "flex", alignItems: "center", gap: "10px" }}>
            <CheckCircle size={15} color="#059669" style={{ flexShrink: 0 }} />
            <span style={{ fontSize: "13px", color: "#059669", fontWeight: 500 }}>
              Voucher {voucher.voucher_number ?? voucher.id} created successfully
            </span>
            <button
              onClick={() => router.push(`/vouchers/${voucher.id}`)}
              style={{ marginLeft: "auto", fontSize: "12px", color: "#059669", background: "none", border: "none", cursor: "pointer", display: "flex", alignItems: "center", gap: "4px" }}
            >
              Review & Approve <ChevronRight size={11} />
            </button>
          </div>
        )}

        {/* Error banner */}
        {createError && (
          <div style={{ padding: "12px 16px", background: "#fef2f2", border: "1px solid #fecaca", borderRadius: "10px", display: "flex", alignItems: "center", gap: "10px" }}>
            <AlertCircle size={15} color="#ef4444" style={{ flexShrink: 0 }} />
            <span style={{ fontSize: "13px", color: "#ef4444" }}>{createError}</span>
          </div>
        )}

        {/* Document meta */}
        <Section title="Document Info">
          <FieldRow label="File Name" value={docName} />
          <FieldRow label="Document Type" value={docType.replace(/_/g, " ")} />
          <FieldRow label="Status" value={doc.status.replace(/_/g, " ")} />
          <FieldRow label="AI Confidence" value={confidence > 0 ? `${(confidence * 100).toFixed(0)}%` : "Processing…"} />
          <FieldRow label="Uploaded" value={doc.created_at ?? doc.uploaded ? new Date((doc.created_at ?? doc.uploaded)!).toLocaleString("en-AE") : "—"} />
          <FieldRow label="Retain through" value={doc.retention_until ?? "Not set"} />
          <FieldRow label="Legal hold" value={doc.legal_hold ? `Yes${doc.legal_hold_reason ? ` — ${doc.legal_hold_reason}` : ""}` : "No"} />
        </Section>

        {doc && extracted && !doc.inventory_protected && (doc.status !== "voucher_created" || doc.can_correct) && (
          <Section title="Review & Correct">
            {!editing ? (
              <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "12px 20px", display: "flex", justifyContent: "space-between", alignItems: "center", gap: "12px" }}>
                <span style={{ fontSize: "13px", color: "#737373" }}>Correct fields against the source. An unposted draft is prepared again; its previous version and every change are retained.</span>
                <Button size="sm" variant="outline" onClick={startEditing}>Edit fields</Button>
              </div>
            ) : (
              <div style={{ padding: "12px 20px", display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "10px" }}>
                {CORRECTABLE.map(f => (
                  <label key={f.key} style={{ display: "flex", flexDirection: "column", gap: "4px", fontSize: "12px", color: "#737373" }}>
                    {f.label}
                    <input
                      value={draft[f.key] ?? ""}
                      onChange={e => setDraft({ ...draft, [f.key]: e.target.value })}
                      style={{ height: "32px", border: "1px solid #e5e5e5", borderRadius: "8px", padding: "0 8px", fontSize: "13px", color: "#192952" }}
                    />
                  </label>
                ))}
                <div style={{gridColumn:'1 / -1',overflowX:'auto'}}>
                  <div style={{display:'flex',flexWrap:'wrap',gap:12,marginBottom:12}}>{(['delivery_notes','receipt_notes'] as const).map(field=><label key={field} style={{flex:1,minWidth:200}}>
                    {field==='delivery_notes'?'Delivery note references':'Receipt / GRN references'} (one per line)
                    <textarea style={{display:'block',width:'100%',border:'1px solid #ddd',borderRadius:6,padding:6}} value={draftNoteRefs[field]} onChange={e=>setDraftNoteRefs(old=>({...old,[field]:e.target.value}))}/>
                  </label>)}</div>
                  <p>Source lines — check descriptions, quantities, rates and VAT against the document.</p>
                  {draftLines.map((line,index)=><div key={index} style={{display:'flex',gap:6,marginBottom:8,minWidth:900}}>
                    {['description','quantity','unit','unit_price','per','discount_amount','amount','vat_rate','godown','batch','cost_centre'].map(key=><label key={key} style={{flex:key==='description'?3:1,minWidth:70}}>
                      <span style={{fontSize:11}}>{key.replaceAll('_',' ')}</span>
                      <input aria-label={`Line ${index+1} ${key.replaceAll('_',' ')}`} style={{width:'100%',padding:6,border:'1px solid #ddd',borderRadius:6}} value={String(line[key]??'')}
                        onChange={e=>setDraftLines(old=>old.map((item,i)=>i===index?{...item,[key]:e.target.value}:item))}/>
                    </label>)}
                    <Button size="sm" variant="outline" onClick={()=>setDraftLines(old=>old.filter((_,i)=>i!==index))}>Remove</Button>
                  </div>)}
                  <Button size="sm" variant="outline" onClick={()=>setDraftLines(old=>[...old,{description:''}])}>Add source line</Button>
                  {((doc?.extracted_data?.document_type || doc?.document_type)==='journal_voucher' || doc?.declared_side==='journal_voucher') && (
                    <div style={{marginTop:16,borderTop:'1px solid #e5e5e5',paddingTop:12}}>
                      <p style={{fontSize:12,color:'#525252'}}>Journal ledger rows — preserve the debit and credit amounts shown in the source.</p>
                      {draftJournalEntries.map((entry,index)=><div key={index} style={{display:'flex',gap:6,marginBottom:8,minWidth:700}}>
                        <label style={{flex:3,minWidth:180}}>Ledger<input aria-label={`Journal entry ${index+1} ledger`} style={{display:'block',width:'100%',padding:6,border:'1px solid #ddd',borderRadius:6}} value={String(entry.ledger_name??'')} onChange={e=>setDraftJournalEntries(old=>old.map((item,i)=>i===index?{...item,ledger_name:e.target.value}:item))}/></label>
                        <label style={{flex:1,minWidth:100}}>Debit<input aria-label={`Journal entry ${index+1} debit`} style={{display:'block',width:'100%',padding:6,border:'1px solid #ddd',borderRadius:6}} value={String(entry.debit??'')} onChange={e=>setDraftJournalEntries(old=>old.map((item,i)=>i===index?{...item,debit:e.target.value}:item))}/></label>
                        <label style={{flex:1,minWidth:100}}>Credit<input aria-label={`Journal entry ${index+1} credit`} style={{display:'block',width:'100%',padding:6,border:'1px solid #ddd',borderRadius:6}} value={String(entry.credit??'')} onChange={e=>setDraftJournalEntries(old=>old.map((item,i)=>i===index?{...item,credit:e.target.value}:item))}/></label>
                        <Button size="sm" variant="outline" onClick={()=>setDraftJournalEntries(old=>old.filter((_,i)=>i!==index))}>Remove</Button>
                      </div>)}
                      <Button size="sm" variant="outline" onClick={()=>setDraftJournalEntries(old=>[...old,{ledger_name:'',debit:null,credit:null}])}>Add journal row</Button>
                    </div>
                  )}
                </div>
                <div style={{ flexWrap: "wrap", minWidth: 0,  gridColumn: "1 / -1", display: "flex", gap: "8px", alignItems: "center" }}>
                  <Button size="sm" disabled={savingFields} onClick={handleSaveFields}>
                    {savingFields ? "Saving…" : "Save corrections"}
                  </Button>
                  <Button size="sm" variant="outline" disabled={savingFields} onClick={() => setEditing(false)}>Cancel</Button>
                  {fieldsError && <span style={{ fontSize: "12px", color: "#ef4444" }}>{fieldsError}</span>}
                </div>
              </div>
            )}
          </Section>
        )}

        {doc.client_id && extracted && ["our_sales_invoice", "our_credit_note", "our_receipt_voucher", "supplier_invoice", "supplier_credit_note", "our_payment_voucher", "cash_payment_voucher"].includes(doc.declared_side || "") && <DocumentPartyReview key={`${doc.id}:${doc.declared_side}:${JSON.stringify(extracted)}`} clientId={doc.client_id} documentId={doc.id} />}

        {extracted?.verified_declared_side && declaredSide === extracted.verified_declared_side && doc.declared_side !== extracted.verified_declared_side && (
          <p role="status">The company TRN identifies this as {extracted.verified_declared_side === "supplier_invoice" ? "a supplier invoice" : extracted.verified_declared_side === "purchase_order" ? "a purchase order issued by this company" : "our sales invoice"}. Click Save to confirm the suggested selection{extracted.verified_declared_side === "purchase_order" ? " and then save the memo record" : " before creating a voucher"}.</p>
        )}
        {extracted?.invoice_direction_review && <p role="alert">Invoice direction needs review: {extracted.invoice_direction_review}</p>}
        {extracted?.intelligence && <FieldChecks key={doc.id} id={doc.id} report={extracted.intelligence} url={doc.file_url} allowed={doc.learning_allowed} />}
        {doc.inventory_protected && <p style={{padding:12,background:"#edf3ff",marginBottom:16}}>This work order supports an approved or verified stock movement. Withdraw an unstarted approval to review it again; posted movements require a separate reviewed stock correction.</p>}
        {doc.updated_at && doc.client_id && extracted && (extracted.document_type==="manufacturing_work_order" || Array.isArray(extracted.manufacturing_inputs) && extracted.manufacturing_inputs.length>0) && <InventoryOperationReview key={`stock-${doc.id}-${doc.updated_at}`} id={doc.id} clientId={doc.client_id} updatedAt={doc.updated_at} source={extracted} />}
        {doc.updated_at && extracted && !isManufacturing && !doc.inventory_protected && (doc.status!=="voucher_created"||doc.can_correct) && <AdvancedAccountingReview key={`terms-${doc.id}-${doc.updated_at}`} id={doc.id} updatedAt={doc.updated_at} source={extracted} savedReview={doc.accounting_review} onSaved={async()=>setDoc(await fetchJson<DocumentDetail>(`${API}/api/v1/documents/${id}`))} />}
        {doc.updated_at && !doc.inventory_protected && !isManufacturing && (doc.file_name||doc.name||"").toLowerCase().endsWith(".pdf") && doc.status!=="voucher_created" && <BundleReview id={doc.id} updatedAt={doc.updated_at} onSaved={async()=>setDoc(await fetchJson<DocumentDetail>(`${API}/api/v1/documents/${id}`))} />}
        {/* Extracted fields */}
        {extracted && (
          <Section title="Extracted Data">
            {extracted.vendor_name && <FieldRow label="Vendor" value={extracted.vendor_name} />}
            {extracted.vendor_trn && <FieldRow label="Vendor TRN" value={extracted.vendor_trn} />}
            {extracted.client_name && <FieldRow label="Client Name" value={extracted.client_name} />}
            {extracted.invoice_number && <FieldRow label="Invoice Number" value={extracted.invoice_number} />}
            {extracted.invoice_date && <FieldRow label="Invoice Date" value={extracted.invoice_date} />}
            {extracted.due_date && <FieldRow label="Due Date" value={extracted.due_date} />}
            {extracted.bank_name && <FieldRow label="Bank" value={extracted.bank_name} />}
            {extracted.account_number && <FieldRow label="Account Number" value={extracted.account_number} />}
            {extracted.account_holder && <FieldRow label="Account Holder" value={extracted.account_holder} />}
            {extracted.period_start && <FieldRow label="Period Start" value={extracted.period_start} />}
            {extracted.period_end && <FieldRow label="Period End" value={extracted.period_end} />}
            {(extracted.opening_balance != null) && <FieldRow label="Opening Balance" value={`${extracted.currency ?? "AED"} ${fmt(extracted.opening_balance)}`} />}
            {(extracted.closing_balance != null) && <FieldRow label="Closing Balance" value={`${extracted.currency ?? "AED"} ${fmt(extracted.closing_balance)}`} />}
            {(extracted.net_amount != null) && <FieldRow label="Net Amount" value={`${extracted.currency ?? "AED"} ${fmt(extracted.net_amount)}`} />}
            {(extracted.vat_amount != null) && <FieldRow label="VAT Amount" value={`${extracted.currency ?? "AED"} ${fmt(extracted.vat_amount)}`} />}
            {(extracted.total_amount != null) && <FieldRow label="Total Amount" value={`${extracted.currency ?? "AED"} ${fmt(extracted.total_amount)}`} />}
            {extracted.notes && <FieldRow label="Notes" value={extracted.notes} />}
            {extracted.journal_entries?.length ? <div style={{padding:'10px 0'}}><strong style={{fontSize:12}}>Journal entries</strong><LineItemsTable items={extracted.journal_entries.map(entry=>({ledger_name:entry.ledger_name,debit:entry.debit,credit:entry.credit,notes:entry.notes}))} /><p style={{fontSize:12,color:journalEntriesReady?'#059669':'#b45309'}}>Debit AED {fmt(journalDebitTotal)} · Credit AED {fmt(journalCreditTotal)} · {journalEntriesReady?'Balanced':'Review required'}</p></div> : null}
            {extracted.godown != null && <FieldRow label="Document Godown" value={extracted.godown} />}
            {extracted.batch != null && <FieldRow label="Document Batch" value={extracted.batch} />}
          </Section>
        )}

        {/* Line items / transactions */}
        {transactions.length > 0 && (
          <Section title={extracted?.transactions ? "Transactions" : "Line Items"}>
            <LineItemsTable items={transactions} />
          </Section>
        )}

        {/* Raw text fallback */}
        {extracted?.raw_text && !extracted.vendor_name && !extracted.bank_name && (
          <Section title="Extracted Text">
            <pre style={{ fontSize: "11px", color: "#525252", whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: "300px", overflowY: "auto", margin: "8px 0 0", lineHeight: 1.6 }}>
              {extracted.raw_text}
            </pre>
          </Section>
        )}

        {/* CTA if no extracted data */}
        {!extracted && (
          <div style={{ padding: "32px 20px", background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", display: "flex", flexDirection: "column", alignItems: "center", gap: "10px" }}>
            {doc.status === "processing" || doc.status === "uploaded" ? (
              <>
                <Clock size={22} color="#b45309" />
                <p style={{ fontSize: "13px", fontWeight: 500, color: "#525252", margin: 0 }}>Extraction in progress</p>
                <p style={{ fontSize: "12px", color: "#5a6b89", margin: 0 }}>AI is processing this document. Refresh in a few seconds.</p>
                <Button variant="outline" size="sm" onClick={() => window.location.reload()}>Refresh</Button>
              </>
            ) : doc.status === "failed" ? (
              <>
                <AlertCircle size={22} color="#ef4444" />
                <p style={{ fontSize: "13px", fontWeight: 500, color: "#525252", margin: 0 }}>Extraction failed</p>
                <p style={{ fontSize: "12px", color: "#5a6b89", margin: 0 }}>The AI could not extract data from this document.</p>
              </>
            ) : (
              <>
                <FileText size={22} color="#5a6b89" />
                <p style={{ fontSize: "13px", fontWeight: 500, color: "#525252", margin: 0 }}>No extracted data</p>
              </>
            )}
          </div>
        )}

        {/* Approve shortcut (if voucher already exists for this doc) */}
        {doc.status === "voucher_created" && !voucher && (
          <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "14px 18px", background: "#eaf0fb", border: "1px solid #c7d2fe", borderRadius: "10px", display: "flex", alignItems: "center", gap: "10px" }}>
            <ThumbsUp size={15} color="#2f52c4" />
            <span style={{ fontSize: "13px", color: "#2f52c4", fontWeight: 500 }}>Voucher already created for this document</span>
            <Button
              variant="outline" size="sm"
              style={{ marginLeft: "auto" }}
              onClick={() => router.push("/vouchers")}
            >
              Go to Vouchers
            </Button>
          </div>
        )}

      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
      {showClientPicker && (
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.3)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 50 }}>
          <div style={{ background: "#fff", borderRadius: "12px", padding: "24px", minWidth: "320px", boxShadow: "0 8px 32px rgba(0,0,0,0.12)" }}>
            <h3 style={{ margin: "0 0 16px", fontSize: "14px", fontWeight: 600 }}>Assign Client to Document</h3>
            {clients.length === 0 && <p style={{ fontSize: "13px", color: "#5a6b89" }}>No clients found.</p>}
            {clients.map(c => (
              <button key={c.id} onClick={() => handleAssignClient(c.id)}
                disabled={assigningClient}
                style={{ display: "block", width: "100%", textAlign: "left", padding: "10px 12px", borderRadius: "8px", border: "1px solid #e3e8f2", marginBottom: "8px", cursor: "pointer", fontSize: "13px", background: "#f3f5fa" }}>
                {c.name}
              </button>
            ))}
            <button onClick={() => setShowClientPicker(false)} style={{ marginTop: "8px", padding: "8px 16px", borderRadius: "8px", border: "1px solid #e3e8f2", cursor: "pointer", fontSize: "13px" }}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  );
}

export default function DocumentDetailPageWrapper() {
  return (
    <Suspense fallback={<WorkspaceLoading title="Document" />}>
      <DocumentDetailPage />
    </Suspense>
  );
}
