"use client";

import { rememberCompany, chosenCompany } from "@/lib/company-selection";
import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Topbar } from "@/components/layout/topbar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Upload, FileText, CheckCircle, Clock, AlertCircle, ChevronDown } from "lucide-react";
import { getDocuments, getClients, uploadDocument, type Document, type Client } from "@/lib/api";

const statusVariant: Record<string, "success" | "warning" | "default"> = {
  verified: "success", review: "warning", pending: "default",
  uploaded: "default", processing: "warning", failed: "default",
  extracted: "success", needs_review: "warning", voucher_created: "success",
};

function docName(doc: import("@/lib/api").Document) {
  return doc.file_name ?? doc.name ?? "—";
}
function docType(doc: import("@/lib/api").Document) {
  const DECLARED_LABEL: Record<string, string> = { our_sales_invoice: "Sales invoice", supplier_invoice: "Purchase invoice", our_credit_note: "Sales credit note", supplier_credit_note: "Purchase credit note", our_receipt_voucher: "Receipt", our_payment_voucher: "Payment", cash_payment_voucher: "Cash payment", bank_charges_voucher: "Bank charges", bank_interest_received_voucher: "Bank interest", journal_voucher: "Journal" };
  if (doc.declared_side && DECLARED_LABEL[doc.declared_side]) return DECLARED_LABEL[doc.declared_side];
  return doc.document_type ?? doc.type ?? "Processing…";
}
function docConfidence(doc: import("@/lib/api").Document): number {
  return doc.confidence_score ?? doc.confidence ?? 0;
}
function docUploaded(doc: import("@/lib/api").Document) {
  const raw = doc.created_at ?? doc.uploaded;
  if (!raw) return "—";
  return new Date(raw).toLocaleDateString("en-AE", { day: "numeric", month: "short", year: "numeric" });
}

const cols = ["Document", "Client", "Type", "AI Confidence", "Status", "Uploaded", ""];

type UploadingFile = {
  id: string;
  name: string;
  progress: number;
  error?: string;
};

export default function DocumentsPage() {
  const router = useRouter();
  const [documents, setDocuments] = useState<Document[]>([]);
  const [allDocuments, setAllDocuments] = useState<Document[]>([]);
  const [clients, setClients] = useState<Client[]>([]);
  const [selectedClientId, setSelectedClientId] = useState<string>("");
  const [showArchived, setShowArchived] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState<UploadingFile[]>([]);
  const [clientDropdownOpen, setClientDropdownOpen] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const fetchDocuments = async () => {
    setLoading(true);
    setError(null);
    try {
      const docs = await getDocuments();
      setAllDocuments(docs);
      setDocuments(docs);
    } catch {
      setError("Failed to load documents. Please retry.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    getClients().then(rows => { setClients(rows); setSelectedClientId(chosenCompany(rows)); }).catch(() => {});
    fetchDocuments();
  }, []);

  useEffect(() => {
    const hasPending = allDocuments.some(
      d => d.status === "uploaded" || d.status === "processing"
    );
    if (!hasPending) return;
    const timer = setInterval(() => {
      getDocuments().then(docs => {
        setAllDocuments(docs);
        setDocuments(selectedClientId ? docs.filter(d => d.client_id === selectedClientId) : docs);
      }).catch(() => {});
    }, 3000);
    return () => clearInterval(timer);
  }, [allDocuments, selectedClientId]);

  useEffect(() => {
    if (!selectedClientId) {
      setDocuments(allDocuments);
    } else {
      setDocuments(allDocuments.filter(d => d.client_id === selectedClientId));
    }
  }, [selectedClientId, allDocuments, clients]);

  const selectedClient = clients.find(c => c.id === selectedClientId);
  const visibleDocuments = documents.filter(doc => showArchived || doc.status !== "archived");
  const archivedCount = documents.filter(doc => doc.status === "archived").length;

  const handleFiles = async (files: FileList | File[]) => {
    const fileArr = Array.from(files);
    if (fileArr.length === 0) return;

    const newUploads: UploadingFile[] = fileArr.map(f => ({
      id: Math.random().toString(36).slice(2),
      name: f.name,
      progress: 0,
    }));
    setUploading(prev => [...prev, ...newUploads]);

    for (let i = 0; i < fileArr.length; i++) {
      const file = fileArr[i];
      const uid = newUploads[i].id;

      setUploading(prev => prev.map(u => u.id === uid ? { ...u, progress: 30 } : u));

      try {
        setUploading(prev => prev.map(u => u.id === uid ? { ...u, progress: 60 } : u));
        const doc = await uploadDocument(file, selectedClientId || undefined);
        setUploading(prev => prev.map(u => u.id === uid ? { ...u, progress: 100 } : u));

        setDocuments(prev => [doc, ...prev]);
        setAllDocuments(prev => [doc, ...prev]);
        setTimeout(() => {
          setUploading(prev => prev.filter(u => u.id !== uid));
        }, 1200);
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : "Upload failed";
        setUploading(prev => prev.map(u => u.id === uid ? { ...u, error: msg, progress: 0 } : u));
      }
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragging(false);
    handleFiles(e.dataTransfer.files);
  };

  const handleInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files) handleFiles(e.target.files);
    e.target.value = "";
  };

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar
        title="Documents"
        subtitle={loading ? "Loading…" : `${visibleDocuments.length} document${visibleDocuments.length !== 1 ? "s" : ""}`}
        actions={
          <>
          <Button size="sm" variant="outline" onClick={()=>router.push('/review')}>Accounting review</Button>
          <Button
            size="sm"
            style={{ display: "flex", alignItems: "center", gap: "5px" }}
            onClick={() => fileInputRef.current?.click()}
          >
            <Upload size={13} /> Upload
          </Button>
          </>
        }
      />

      <input
        ref={fileInputRef}
        type="file"
        multiple
        accept=".pdf,.xlsx,.xls,.docx,.doc,.csv,.png,.jpg,.jpeg"
        style={{ display: "none" }}
        onChange={handleInputChange}
      />

      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: "16px", minWidth: 0 }}>

        {/* Upload Zone */}
        <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", padding: "20px", display: "flex", flexDirection: "column", gap: "14px" }}>

          {/* Client Selector */}
          <div style={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
            <span style={{ fontSize: "12px", fontWeight: 500, color: "#525252", whiteSpace: "nowrap" }}>Upload for:</span>
            <div style={{ position: "relative" }}>
              <button
                onClick={() => setClientDropdownOpen(o => !o)}
                style={{ display: "flex", alignItems: "center", gap: "6px", padding: "6px 10px", maxWidth: "min(360px, calc(100vw - 48px))", border: "1px solid #e3e8f2", borderRadius: "8px", background: "#f3f5fa", cursor: "pointer", fontSize: "12px", color: selectedClient ? "#192952" : "#5a6b89", fontWeight: selectedClient ? 500 : 400 }}
              >
                {selectedClient ? selectedClient.name : "Select client (optional)"}
                <ChevronDown size={12} color="#5a6b89" />
              </button>
              {clientDropdownOpen && (
                <div style={{ position: "absolute", top: "calc(100% + 4px)", left: 0, width: "min(300px, calc(100vw - 32px))", maxHeight: "min(320px, calc(100vh - 120px))", background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "10px", boxShadow: "0 4px 16px rgba(0,0,0,0.08)", zIndex: 50, overflowY: "auto", overflowX: "hidden" }}>
                  <div
                    onClick={() => { setSelectedClientId(rememberCompany("")); setClientDropdownOpen(false); }}
                    style={{ padding: "9px 14px", fontSize: "12px", color: "#5a6b89", cursor: "pointer", borderBottom: "1px solid #e3e8f2" }}
                    onMouseEnter={e => (e.currentTarget.style.background = "#f3f5fa")}
                    onMouseLeave={e => (e.currentTarget.style.background = "transparent")}
                  >
                    No client
                  </div>
                  {clients.map(c => (
                    <div
                      key={c.id}
                      onClick={() => { setSelectedClientId(rememberCompany(c.id)); setClientDropdownOpen(false); }}
                      style={{ padding: "9px 14px", fontSize: "12px", color: "#192952", cursor: "pointer", fontWeight: c.id === selectedClientId ? 500 : 400, background: c.id === selectedClientId ? "#eaf0fb" : "transparent" }}
                      onMouseEnter={e => { if (c.id !== selectedClientId) e.currentTarget.style.background = "#f3f5fa"; }}
                      onMouseLeave={e => { if (c.id !== selectedClientId) e.currentTarget.style.background = "transparent"; }}
                    >
                      {c.name}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <button
            type="button"
            className="document-dropzone"
            data-dragging={dragging}
            onDragOver={event => { event.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
          >
            <span className="document-dropzone-icon"><Upload size={19} aria-hidden /></span>
            <strong>Drop files here or browse</strong>
            <span className="document-dropzone-hint">PDF and images for extraction. Office and CSV files are kept as evidence. Up to 25 MB per file.</span>
          </button>

          {/* Upload Progress Items */}
          {uploading.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
              {uploading.map(u => (
                <div key={u.id} style={{ display: "flex", alignItems: "center", gap: "10px", padding: "8px 12px", background: u.error ? "#fef2f2" : "#f3f5fa", border: `1px solid ${u.error ? "#fecaca" : "#e3e8f2"}`, borderRadius: "8px" }}>
                  <FileText size={13} color={u.error ? "#ef4444" : "#5a6b89"} style={{ flexShrink: 0 }} />
                  <span style={{ fontSize: "12px", color: u.error ? "#ef4444" : "#192952", flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {u.name}
                  </span>
                  {u.error ? (
                    <span style={{ fontSize: "11px", color: "#ef4444", display: "flex", alignItems: "center", gap: "4px", flexShrink: 0 }}>
                      <AlertCircle size={11} /> {u.error}
                    </span>
                  ) : u.progress === 100 ? (
                    <CheckCircle size={13} color="#059669" style={{ flexShrink: 0 }} />
                  ) : (
                    <div style={{ width: "80px", height: "4px", borderRadius: "9999px", background: "#e5e5e5", overflow: "hidden", flexShrink: 0 }}>
                      <div style={{ width: `${u.progress}%`, height: "100%", borderRadius: "9999px", background: "#2f52c4", transition: "width 0.4s ease" }} />
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Documents Table */}
        <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", overflow: "hidden" }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10, padding: "14px 20px", borderBottom: "1px solid #e3e8f2" }}>
            <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952" }}>All Documents</span>
            <div style={{ display: "flex", alignItems: "center", gap: "14px", flexWrap: "wrap" }}>
              {archivedCount > 0 && <button type="button" onClick={() => setShowArchived(value => !value)} aria-pressed={showArchived} style={{ border: 0, background: "transparent", color: "#2f52c4", cursor: "pointer", font: "inherit", fontSize: 12 }}>
                {showArchived ? "Hide archived" : `Show archived (${archivedCount})`}
              </button>}
              <span style={{ display: "flex", alignItems: "center", gap: "5px", fontSize: "11px", color: "#5a6b89" }}><CheckCircle size={12} color="#059669" /> Verified</span>
              <span style={{ display: "flex", alignItems: "center", gap: "5px", fontSize: "11px", color: "#5a6b89" }}><Clock size={12} color="#b45309" /> In Review</span>
            </div>
          </div>

          {loading ? (
            <div style={{ padding: "48px 20px", display: "flex", alignItems: "center", justifyContent: "center", gap: "10px" }}>
              <div style={{ width: "18px", height: "18px", border: "2px solid #e3e8f2", borderTopColor: "#2f52c4", borderRadius: "50%", animation: "spin 0.7s linear infinite" }} />
              <span style={{ fontSize: "13px", color: "#5a6b89" }}>Loading documents…</span>
            </div>
          ) : error ? (
            <div style={{ padding: "32px 20px", display: "flex", flexDirection: "column", alignItems: "center", gap: "10px" }}>
              <AlertCircle size={20} color="#ef4444" />
              <span style={{ fontSize: "13px", color: "#525252" }}>{error}</span>
              <Button variant="outline" size="sm" onClick={() => fetchDocuments()}>Retry</Button>
            </div>
          ) : visibleDocuments.length === 0 ? (
            <div style={{ padding: "48px 20px", display: "flex", flexDirection: "column", alignItems: "center", gap: "8px" }}>
              <FileText size={28} color="#d4d4d4" />
              <p style={{ fontSize: "13px", fontWeight: 500, color: "#525252", margin: 0 }}>{archivedCount > 0 && !showArchived ? "No active documents" : "No documents yet"}</p>
              <p style={{ fontSize: "12px", color: "#5a6b89", margin: 0 }}>{archivedCount > 0 && !showArchived ? "Archived documents are hidden. Show archived to view them." : "Upload your first document above to get started"}</p>
            </div>
          ) : (
            <div style={{ width: "100%", overflowX: "auto", overscrollBehaviorX: "contain" }}>
            <table className="action-table" style={{ width: "100%", minWidth: 900, borderCollapse: "collapse" }}>
              <thead>
                <tr style={{ borderBottom: "1px solid #e3e8f2" }}>
                  {cols.map(h => (
                    <th key={h} style={{ padding: "10px 20px", textAlign: "left", fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em", whiteSpace: "nowrap" }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                  {visibleDocuments.map((doc, i) => (
                  <tr
                    key={doc.id}
                    onClick={() => router.push(`/documents/${doc.id}`)}
                    style={{ borderBottom: i < visibleDocuments.length - 1 ? "1px solid #e3e8f2" : "none", cursor: "pointer" }}
                    onMouseEnter={e => (e.currentTarget.style.background = "#f5f5f5")}
                    onMouseLeave={e => (e.currentTarget.style.background = "transparent")}
                  >
                    <td style={{ padding: "12px 20px", whiteSpace: "nowrap" }}>
                      <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                        <FileText size={14} color="#5a6b89" style={{ flexShrink: 0 }} />
                        <span style={{ fontSize: "13px", fontWeight: 500, color: "#192952", maxWidth: "200px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{docName(doc)}</span>
                      </div>
                    </td>
                    <td style={{ padding: "12px 20px", fontSize: "13px", color: "#525252", whiteSpace: "nowrap" }}>
                      {clients.find(c => c.id === doc.client_id)?.name ?? doc.client ?? "—"}
                    </td>
                    <td style={{ padding: "12px 20px", fontSize: "13px", color: "#525252", whiteSpace: "nowrap" }}>{docType(doc)}</td>
                    <td style={{ padding: "12px 20px", whiteSpace: "nowrap" }}>
                      {docConfidence(doc) > 0 ? (
                        <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                          <div style={{ width: "56px", height: "5px", borderRadius: "9999px", background: "#f0f0f0", overflow: "hidden" }}>
                            <div style={{ width: `${docConfidence(doc) * 100}%`, height: "100%", borderRadius: "9999px", background: docConfidence(doc) >= 0.85 ? "#059669" : docConfidence(doc) >= 0.60 ? "#b45309" : "#ef4444" }} />
                          </div>
                          <span style={{ fontSize: "11px", color: "#5a6b89" }}>{(docConfidence(doc) * 100).toFixed(0)}%</span>
                        </div>
                      ) : <span style={{ fontSize: "12px", color: "#5a6b89" }}>Processing…</span>}
                    </td>
                    <td style={{ padding: "12px 20px", whiteSpace: "nowrap" }}>
                      <Badge variant={statusVariant[doc.status] ?? "default"}>{doc.status}</Badge>
                    </td>
                    <td style={{ padding: "12px 20px", fontSize: "13px", color: "#5a6b89", whiteSpace: "nowrap" }}>{docUploaded(doc)}</td>
                    <td style={{ padding: "12px 24px 12px 20px", whiteSpace: "nowrap", textAlign: "right" }}>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => router.push(`/documents/${doc.id}`)}
                      >
                        View
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
          )}
        </div>
      </div>

      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
