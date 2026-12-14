"use client";

import { useEffect, useState, Suspense } from "react";
import { useRouter, useParams } from "next/navigation";
import { Topbar } from "@/components/layout/topbar";
import { AlertCircle, ArrowLeft, CheckCircle, Loader2, RefreshCw, Send, Plus, Trash2, Save, Download } from "lucide-react";
import { approveVoucher, getLedgers, type Ledger } from "@/lib/api";
import { TradingEditor } from "@/components/trading-editor";
const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

function authH(): Record<string, string> {
  const t = typeof window !== "undefined" ? localStorage.getItem("clearbook_token") : null;
  return t ? { Authorization: `Bearer ${t}` } : {};
}

const statusStyle: Record<string, { bg: string; color: string }> = {
  queued_for_tally: { bg: "#fef3c7", color: "#b45309" },
  approved:         { bg: "#d1fae5", color: "#059669" },
  pending:          { bg: "#fef3c7", color: "#b45309" },
  pending_approval: { bg: "#fef3c7", color: "#b45309" },
  rejected:         { bg: "#fee2e2", color: "#dc2626" },
  verification_failed: { bg: "#fee2e2", color: "#b91c1c" },
  posting_to_tally: { bg: "#dbeafe", color: "#1d4ed8" },
  draft:            { bg: "#f5f5f5", color: "#737373" },
  cancelled:        { bg: "#fee2e2", color: "#dc2626" },
};
const fallbackStyle = { bg: "#f5f5f5", color: "#737373" };

function FieldRow({ label, value }: { label: string; value?: string | number | null }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "3px" }}>
      <span style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>{label}</span>
      <span style={{ fontSize: "13.5px", color: "#192952" }}>{value ?? "—"}</span>
    </div>
  );
}

interface LedgerEntry {
  ledger_name: string;
  is_debit: boolean;
  vat_amount?: number;
  bill_ref?: string;
  amount: number;
  notes?: string;
  cost_centre?: string;
}

function emptyEntry(): LedgerEntry {
  return { ledger_name: "", is_debit: true, amount: 0, vat_amount: 0, bill_ref: "" };
}

function VoucherDetailPage() {
  const router = useRouter();
  const params = useParams();
  const id = params?.id as string;

  const [tradingDirty, setTradingDirty] = useState(false);
  const [entriesDirty, setEntriesDirty] = useState(false);
  const [voucher, setVoucher] = useState<any>(null);
  const [clients, setClients] = useState<any[]>([]);
  const [ledgers, setLedgers] = useState<Ledger[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [approving, setApproving] = useState(false);
  const [approveSuccess, setApproveSuccess] = useState(false);
  const [approveError, setApproveError] = useState("");

  // Tally posting state
  const [posting, setPosting] = useState(false);
  const [postSuccess, setPostSuccess] = useState(false);
  const [postError, setPostError] = useState("");
  const [queuedMsg, setQueuedMsg] = useState("");
  const [marking, setMarking] = useState(false);
  const [markError, setMarkError] = useState("");
  const [editingNarration, setEditingNarration] = useState(false);
  const [narrationDraft, setNarrationDraft] = useState("");
  const [savingNarration, setSavingNarration] = useState(false);
  const [narrationError, setNarrationError] = useState("");
  const [replacementCreating, setReplacementCreating] = useState(false);

  // Ledger entries editor state
  const [entries, setEntries] = useState<LedgerEntry[]>([]);
  const [savingEntries, setSavingEntries] = useState(false);
  const [saveEntriesSuccess, setSaveEntriesSuccess] = useState(false);
  const [saveEntriesError, setSaveEntriesError] = useState("");

  // Credit note: invoice it reverses
  const [refInvoice, setRefInvoice] = useState("");
  const [savingRef, setSavingRef] = useState(false);
  const [refSuccess, setRefSuccess] = useState(false);
  const [refError, setRefError] = useState("");

  useEffect(() => {
    if (!id || (!posting && voucher?.status !== "posting_to_tally")) return;
    let active = true, inFlight = false;
    const controller = new AbortController();
    const timer = setInterval(async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const response = await fetch(`${API}/api/v1/vouchers/${id}`, { headers: authH(), cache: "no-store", signal: controller.signal });
        if (response.ok) {
          const current = await response.json();
          if (active) setVoucher(current);
        }
      } catch { /* The posting result and durable progress remain available after reconnection. */ }
      finally { inFlight = false; }
    }, 4000);
    return () => { active = false; clearInterval(timer); controller.abort(); };
  }, [id, posting, voucher?.status]);

  useEffect(() => {
    if (!id) return;
    setLoading(true);
    Promise.all([
      fetch(`${API}/api/v1/vouchers/${id}`, { headers: authH() }).then(r => {
        if (!r.ok) throw new Error(`Error ${r.status}`);
        return r.json();
      }),
      fetch(`${API}/api/v1/clients/`, { headers: authH() }).then(r => r.json()).catch(() => []),
      getLedgers().catch(() => []),
    ])
      .then(([voucherData, clientsData, ledgersData]) => {
        setVoucher(voucherData);
        setNarrationDraft(voucherData?.narration || "");
        setClients(Array.isArray(clientsData) ? clientsData : clientsData?.items ?? []);
        setLedgers(Array.isArray(ledgersData) ? ledgersData : []);

        // Populate entries editor from approved_entries or ledger_entries
        const raw: any[] = voucherData?.approved_entries || voucherData?.ai_suggested_data?.entries || [];
        if (raw.length > 0) {
          setEntries(raw.map((e: any) => ({
            ledger_name: e.ledger_name || "",
            is_debit: e.is_debit !== false,
            amount: parseFloat(e.amount) || 0,
            notes: e.notes || "",
            cost_centre: e.cost_centre || "",
            bill_ref: e.bill_ref || "",
            vat_amount: e.vat_amount || 0,
          })));
        } else {
          // Start with two blank rows for convenience
          setEntries([emptyEntry(), { ...emptyEntry(), is_debit: false }]);
        }

        setLoading(false);
      })
      .catch(e => { setError(e.message || "Failed to load voucher"); setLoading(false); });
  }, [id]);

  async function handleApprove() {
    if (!voucher) return;
    setApproving(true);
    setApproveError("");
    try {
      const updated = await approveVoucher(voucher.id);
      setVoucher((prev: any) => ({ ...prev, ...(updated?.id ? updated : {}), status: "approved" }));
      setApproveSuccess(true);
    } catch (e: any) {
      setApproveError(e?.message || "Failed to approve voucher");
    } finally {
      setApproving(false);
    }
  }

  async function handleSubmit() {
    if (!voucher) return;
    setApproving(true);
    setApproveError("");
    try {
      const res = await fetch(`${API}/api/v1/vouchers/${voucher.id}/submit`, { method: "POST", headers: authH() });
      if (res.ok) {
        const updated = await res.json();
        setVoucher((prev: any) => ({ ...prev, ...(updated?.id ? updated : {}), status: "pending_approval" }));
      } else {
        const failure = await res.json();
        throw new Error(typeof failure.detail === "string" ? failure.detail : "Could not submit voucher");
      }
    } catch (e) {
      setApproveError(e instanceof Error ? e.message : "Could not submit voucher");
    } finally {
      setApproving(false);
    }
  }

  async function handleSaveEntries() {
    if (!voucher) return;
    setSaveEntriesError("");
    setSaveEntriesSuccess(false);

    // Validate — at least one row, all rows filled
    const valid = entries.filter(e => e.ledger_name.trim() && e.amount > 0);
    if (valid.length !== entries.length) {
      setSaveEntriesError("Complete every ledger row or remove it before saving.");
      return;
    }
    if (valid.length === 0) {
      setSaveEntriesError("Add at least one entry with a ledger name and amount.");
      return;
    }

    // Warn if debits ≠ credits (soft warning, don't block)
    const totalDebit = valid.filter(e => e.is_debit).reduce((s, e) => s + e.amount, 0);
    const totalCredit = valid.filter(e => !e.is_debit).reduce((s, e) => s + e.amount, 0);
    if (Math.abs(totalDebit - totalCredit) > 0.01) {
      setSaveEntriesError(`Debits (${totalDebit.toFixed(2)}) ≠ Credits (${totalCredit.toFixed(2)}). Save anyway? Fix the amounts and try again, or Tally will reject the voucher.`);
      return;
    }

    setSavingEntries(true);
    try {
      const res = await fetch(`${API}/api/v1/vouchers/${voucher.id}/update-entries`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authH() },
        body: JSON.stringify({ entries: valid, expected_updated_at: voucher.updated_at }),
      });
      if (res.ok) {
        const updated = await res.json();
        setVoucher(updated);
        setEntriesDirty(false);
        setSaveEntriesSuccess(true);
        setTimeout(() => setSaveEntriesSuccess(false), 3000);
      } else {
        const err = await res.json().catch(() => ({}));
        setSaveEntriesError(typeof err?.detail === "string" ? err.detail : "Failed to save entries.");
      }
    } catch (e: any) {
      setSaveEntriesError(e?.message || "Network error saving entries.");
    } finally {
      setSavingEntries(false);
    }
  }

  async function markCancelledInTally() {
    if (!window.confirm(voucher?.tally_linked_posting ? "Cancel every created linked note and the invoice in Tally first. Clearbook will verify their cancellation before allowing a replacement. Continue?" : "Only continue after you have cancelled this voucher in Tally. Mark it cancelled in Clearbook?")) return;
    setMarking(true);
    setMarkError("");
    try {
      const res = await fetch(`${API}/api/v1/vouchers/${voucher?.id}/mark-cancelled-in-tally`, {
        method: "POST",
        headers: authH(),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Could not verify cancellation (HTTP ${res.status})`);
      setVoucher((v: any) => ({ ...v, status: data.status, raw_status: data.status }));
      const fresh = await fetch(`${API}/api/v1/vouchers/${voucher?.id}`, { headers: authH() });
      if (fresh.ok) setVoucher(await fresh.json());
    } catch (e: any) {
      setMarkError(e?.message || "Could not mark as cancelled");
    } finally {
      setMarking(false);
    }
  }

  async function saveNarration() {
    if (!voucher) return;
    setSavingNarration(true); setNarrationError("");
    try {
      const res = await fetch(`${API}/api/v1/vouchers/${voucher.id}/narration`, {
        method: "PUT", headers: { "Content-Type": "application/json", ...authH() },
        body: JSON.stringify({ narration: narrationDraft }),
      });
      if (!res.ok) throw new Error(`Could not save narration (HTTP ${res.status})`);
      const updated = await res.json();
      setVoucher(updated); setEditingNarration(false);
    } catch (e: any) { setNarrationError(e?.message || "Could not save narration"); }
    finally { setSavingNarration(false); }
  }

  async function createReplacement() {
    if (!voucher) return;
    setReplacementCreating(true);
    try {
      const res = await fetch(`${API}/api/v1/vouchers/${voucher.id}/replacement`, { method: "POST", headers: authH() });
      const data = await res.json();
      if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not create replacement");
      router.push(`/vouchers/${data.id}`);
    } catch (e: any) { setMarkError(e?.message || "Could not create replacement"); }
    finally { setReplacementCreating(false); }
  }

  async function handlePostToTally(repost: boolean = false, retryAsNew: boolean = false) {
    if (!voucher) return;
    if (retryAsNew && !window.confirm(`Before continuing, confirm you checked Tally company "${voucher.tally_company || clients.find((c: any) => c.id === voucher.client_id)?.tally_company || "the saved company"}" in Day Book for ${voucher.date || voucher.voucher_date}, and no voucher with reference ${voucher.reference_number || "shown on this voucher"} exists. Clearbook will run its own duplicate checks; if either check finds a possible match, it will stop. Continue with a new posting only if the Day Book search was empty.`)) return;
    if (repost && !window.confirm(voucher.logistics_mode === "linked_notes" ? "Recovery checks the existing notes and invoice, then continues missing steps. Keep the same invoice; review any stock or mapping mismatch before retrying. Continue?" : "Re-post will update the voucher already in Tally. Continue?")) return;

    // Use the client's saved Tally config (from the client record)
    const clientRecord = clients.find((c: any) => c.id === voucher.client_id);
    const tallyConfig = {
      host: clientRecord?.tally_host || "localhost",
      port: clientRecord?.tally_port || 9000,
      company: clientRecord?.tally_company || "",
    };

    if (!tallyConfig.company) {
      setPostError("Tally company not configured. Open the client's Tally tab and save the company name first.");
      return;
    }

    setPosting(true);
    setPostError("");
    setQueuedMsg("");
    setPostSuccess(false);
    try {
      const qp = new URLSearchParams({
        tally_company: tallyConfig.company,
        tally_host: tallyConfig.host,
        tally_port: String(tallyConfig.port),
        ...(repost ? { repost: "true" } : {}),
        ...(retryAsNew ? { retry_as_new: "true" } : {}),
      });
      const res = await fetch(
        `${API}/api/v1/vouchers/${voucher.id}/post-to-tally?${qp}`,
        { method: "POST", headers: authH() }
      );
      if (res.ok) {
        const data = await res.json();
        if (data.status) setVoucher((prev: any) => ({ ...prev, status: data.status, raw_status: data.status, tally_linked_posting: data.linked_posting || prev.tally_linked_posting }));
        if (data?.queued) {
          setQueuedMsg(data.message || "Saved. It will post to Tally automatically when the PC is back.");
          setVoucher((prev: any) => ({ ...prev, status: "queued_for_tally" }));
        } else if (data?.success === false) {
          setPostError(data?.error || "Tally rejected the voucher. Check ledger names exist in Tally.");
        } else {
          if (data?.id) setVoucher((prev: any) => ({ ...prev, ...data }));
          if (data?.verified === true) {
            setPostSuccess(true);
            setVoucher((prev: any) => ({ ...prev, status: "synced_to_tally", tally_verified_at: new Date().toISOString() }));
          } else {
            setVoucher((prev: any) => ({ ...prev, status: "verification_failed", tally_verified_at: null }));
            setPostError("Tally may have accepted the voucher, but Clearbook could not verify it by read-back. Reconcile in Tally and retry the existing posting; do not create another voucher.");
          }
        }
      } else {
        const err = await res.json().catch(() => ({}));
        const errMsg = Array.isArray(err?.detail)
          ? err.detail.map((e: any) => e.msg || JSON.stringify(e)).join("; ")
          : typeof err?.detail === "string"
          ? err.detail
          : `Failed to post to Tally (${res.status})`;
        setPostError(errMsg);
      }
    } catch (e: any) {
      setPostError(e?.message || "Could not reach Tally. Check your Tally connection.");
    } finally {
      try {
        const fresh = await fetch(`${API}/api/v1/vouchers/${voucher.id}`, { headers: authH() });
        if (fresh.ok) setVoucher(await fresh.json());
      } catch { /* Keep the result/error visible; the next refresh can retrieve durable progress. */ }
      setPosting(false);
    }
  }

  function updateEntry(idx: number, field: keyof LedgerEntry, value: any) {
    setEntriesDirty(true);
    setEntries(prev => prev.map((e, i) => i === idx ? { ...e, [field]: value } : e));
    setSaveEntriesError("");
    setSaveEntriesSuccess(false);
  }
  function addRow() {
    setEntries(prev => [...prev, emptyEntry()]);
  }
  function removeRow(idx: number) {
    setEntries(prev => prev.filter((_, i) => i !== idx));
  }

  const totalDebit = entries.filter(e => e.is_debit).reduce((s, e) => s + (parseFloat(String(e.amount)) || 0), 0);
  const totalCredit = entries.filter(e => !e.is_debit).reduce((s, e) => s + (parseFloat(String(e.amount)) || 0), 0);
  const balanced = Math.abs(totalDebit - totalCredit) < 0.01;
  const reviewFlags: { code: string; message: string }[] = (voucher as any)?.review_flags ?? [];

  const isApproved = voucher?.status === "approved";
  const isPending = voucher?.status === "pending" || voucher?.status === "pending_approval";
  const isDraft = voucher?.status === "draft";
  const isPosted = voucher?.status === "synced_to_tally" || voucher?.status === "posted_to_tally";
  const isVerificationFailed = voucher?.status === "verification_failed";
  const isPostingToTally = voucher?.status === "posting_to_tally";
  const postingStartedAt: string | undefined = voucher?.tally_post_started_at;
  const postingStartedUtc = postingStartedAt && /(?:Z|[+-]\d{2}:\d{2})$/.test(postingStartedAt) ? postingStartedAt : `${postingStartedAt}Z`;
  const canRecoverStalledPost = isPostingToTally && postingStartedAt
    ? Date.now() - new Date(postingStartedUtc).getTime() >= 5 * 60 * 1000
    : false;
  const isQueued = voucher?.status === "queued_for_tally";
  // Posted vouchers stay editable so the change can be re-posted; the backend refuses synced_to_tally.
  const canEditEntries = ["draft", "pending_approval"].includes(voucher?.raw_status || voucher?.status);
  const statusSt = voucher ? (statusStyle[voucher.status] ?? fallbackStyle) : fallbackStyle;

  const clientId = voucher?.client_id || voucher?.client;
  const clientObj = clients.find((c: any) => c.id === clientId);
  const clientName = voucher?.client_name || clientObj?.name || clientId || "—";

  const formattedAmount = voucher?.amount
    ? Number(voucher.amount).toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : "—";

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar
        title="Voucher Detail"
        subtitle={voucher?.id ? `#${voucher.id.slice(0, 8)}…` : "Loading…"}
        actions={
          <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px" }}>
            {voucher && (
              <a
                href={`${API}/vouchers/${voucher.id}/pdf`}
                target="_blank"
                rel="noreferrer"
                onClick={e => {
                  e.preventDefault();
                  const token = typeof window !== "undefined" ? (localStorage.getItem("clearbook_token") || localStorage.getItem("access_token")) : null;
                  fetch(`${API}/vouchers/${voucher.id}/pdf`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
                    .then(r => r.blob()).then(blob => {
                      const url = URL.createObjectURL(blob);
                      const a = document.createElement("a");
                      a.href = url; a.download = `voucher_${voucher.id.slice(0, 8)}.pdf`; a.click();
                      URL.revokeObjectURL(url);
                    });
                }}
                style={{ height: "32px", padding: "0 14px", background: "#2f52c4", border: "none", borderRadius: "8px", fontSize: "12.5px", color: "#fff", cursor: "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px", textDecoration: "none" }}
              >
                <Download size={13} />
                Download PDF
              </a>
            )}
            <button
              onClick={() => router.push("/vouchers")}
              style={{ height: "32px", padding: "0 14px", background: "none", border: "1px solid #e0e0e0", borderRadius: "8px", fontSize: "12.5px", color: "#525252", cursor: "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
              onMouseEnter={e => (e.currentTarget.style.background = "#f5f5f5")}
              onMouseLeave={e => (e.currentTarget.style.background = "none")}
            >
              <ArrowLeft size={13} />
              Back to Vouchers
            </button>
          </div>
        }
      />

      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", display: "flex", flexDirection: "column", gap: "16px", maxWidth: "900px" }}>

        {loading && (
          <div style={{ display: "flex", alignItems: "center", justifyContent: "center", padding: "80px 0", gap: "10px" }}>
            <Loader2 size={18} color="#2f52c4" style={{ animation: "spin 1s linear infinite" }} />
            <span style={{ fontSize: "13px", color: "#5a6b89" }}>Loading voucher…</span>
          </div>
        )}

        {!loading && error && (
          <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{error}</span>
          </div>
        )}

        {approveSuccess && (
          <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#d1fae5", border: "1px solid #6ee7b7", borderRadius: "8px" }}>
            <CheckCircle size={14} color="#059669" />
            <span style={{ fontSize: "13px", color: "#059669", fontWeight: 500 }}>Voucher approved successfully.</span>
          </div>
        )}

        {postSuccess && (
          <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#d1fae5", border: "1px solid #6ee7b7", borderRadius: "8px" }}>
            <CheckCircle size={14} color="#059669" />
            <span style={{ fontSize: "13px", color: "#059669", fontWeight: 500 }}>Voucher posted to Tally successfully.</span>
          </div>
        )}

        {queuedMsg && (
          <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fffbeb", border: "1px solid #fcd34d", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#b45309" />
            <span style={{ fontSize: "13px", color: "#92400e" }}>{queuedMsg}</span>
          </div>
        )}

        {postError && (
          <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{postError}</span>
            <button onClick={() => setPostError("")} style={{ marginLeft: "auto", fontSize: "12px", color: "#525252", background: "none", border: "none", cursor: "pointer" }}>Dismiss</button>
          </div>
        )}

        {approveError && (
          <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
            <AlertCircle size={14} color="#dc2626" />
            <span style={{ fontSize: "13px", color: "#dc2626" }}>{approveError}</span>
          </div>
        )}

        {!loading && !error && voucher && (
          <>
            {/* Header card — status + action buttons */}
            <div style={{ flexWrap: "wrap", minWidth: 0,  background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", padding: "20px 24px", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                <span style={{ fontSize: "12px", color: "#5a6b89", fontWeight: 500 }}>Status</span>
                <span style={{ display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px", fontWeight: 600, padding: "4px 10px", borderRadius: "9999px", background: statusSt.bg, color: statusSt.color }}>
                  <span style={{ width: "6px", height: "6px", borderRadius: "50%", background: statusSt.color, flexShrink: 0 }} />
                  {voucher.status.replace(/_/g, " ")}
                </span>
              </div>

              <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", gap: "10px" }}>
                {isDraft && !approveSuccess && (
                  <button onClick={handleSubmit} disabled={approving || tradingDirty || entriesDirty || savingEntries}
                    style={{ height: "36px", padding: "0 20px", background: approving ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: approving ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
                    onMouseEnter={e => { if (!approving) e.currentTarget.style.background = "#2444a8"; }}
                    onMouseLeave={e => { if (!approving) e.currentTarget.style.background = "#2f52c4"; }}
                  >
                    {approving && <Loader2 size={13} style={{ animation: "spin 1s linear infinite" }} />}
                    {approving ? "Submitting…" : "Submit for Approval"}
                  </button>
                )}

                {isPending && !approveSuccess && (
                  <button onClick={handleApprove} disabled={approving || tradingDirty || entriesDirty || savingEntries}
                    style={{ height: "36px", padding: "0 20px", background: approving ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: approving ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
                    onMouseEnter={e => { if (!approving) e.currentTarget.style.background = "#2444a8"; }}
                    onMouseLeave={e => { if (!approving) e.currentTarget.style.background = "#2f52c4"; }}
                  >
                    {approving && <Loader2 size={13} style={{ animation: "spin 1s linear infinite" }} />}
                    {approving ? "Approving…" : "Approve Voucher"}
                  </button>
                )}

                {(isApproved || isQueued) && !postSuccess && (
                  <button onClick={() => handlePostToTally(false)} disabled={posting}
                    style={{ height: "36px", padding: "0 20px", background: posting ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: posting ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "7px" }}
                    onMouseEnter={e => { if (!posting) e.currentTarget.style.background = "#2444a8"; }}
                    onMouseLeave={e => { if (!posting) e.currentTarget.style.background = "#2f52c4"; }}
                  >
                    {posting ? <Loader2 size={13} style={{ animation: "spin 1s linear infinite" }} /> : <Send size={13} />}
                    {posting ? "Posting…" : "Post to Tally"}
                  </button>
                )}

                {(isPosted || (isVerificationFailed && voucher.tally_linked_posting)) && (
                  <button onClick={markCancelledInTally} disabled={marking}
                    title="Use after cancelling the invoice and every created linked note in Tally"
                    style={{ height: "36px", padding: "0 20px", background: "#ffffff", color: marking ? "#5a6b89" : "#dc2626", border: "1px solid #dc2626", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: marking ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)" }}
                  >
                    {marking ? "Checking…" : voucher.tally_linked_posting ? "Verify linked cancellation" : "Mark cancelled in Tally"}
                  </button>
                )}
                {voucher?.status === "cancelled_in_tally" && (
                  <button onClick={createReplacement} disabled={replacementCreating}
                    style={{ height: "36px", padding: "0 20px", background: "#2f52c4", color: "#ffffff", border: "none", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: replacementCreating ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)" }}>
                    {replacementCreating ? "Creating…" : "Create corrected replacement"}
                  </button>
                )}
                {markError && <span style={{ fontSize: "13px", color: "#dc2626" }}>{markError}</span>}
                {isPosted && (
                  <button onClick={() => handlePostToTally(true)} disabled={posting}
                    title={voucher.logistics_mode === "linked_notes" ? "Recheck the existing notes, tracking links and invoice" : "Update the voucher already in Tally with the current entries"}
                    style={{ height: "36px", padding: "0 20px", background: "#ffffff", color: posting ? "#5a6b89" : "#2f52c4", border: "1px solid #2f52c4", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: posting ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "7px" }}
                  >
                    {posting ? <Loader2 size={13} style={{ animation: "spin 1s linear infinite" }} /> : <RefreshCw size={13} />}
                    {posting ? "Checking…" : voucher.logistics_mode === "linked_notes" ? "Recheck linked posting" : "Re-post to Tally"}
                  </button>
                )}
                {(isVerificationFailed || canRecoverStalledPost) && (
                  <button onClick={() => handlePostToTally(true)} disabled={posting}
                    title={voucher.logistics_mode === "linked_notes" ? "Read existing notes and invoice before continuing missing steps" : "Retry as an update to the existing voucher identity in Tally"}
                    style={{ height: "36px", padding: "0 16px", background: "#fff", color: "#b91c1c", border: "1px solid #b91c1c", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: posting ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "7px" }}>
                    {posting ? <Loader2 size={13} style={{ animation: "spin 1s linear infinite" }} /> : <RefreshCw size={13} />}
                    {posting ? "Retrying…" : voucher.logistics_mode === "linked_notes" ? "Recover linked notes & invoice" : isPostingToTally ? "Recover interrupted Tally post" : "Re-verify / update existing voucher"}
                  </button>
                )}
                {isVerificationFailed && (
                  <button onClick={() => handlePostToTally(false, true)} disabled={posting}
                    title="Use only after confirming the voucher is absent from the correct Tally company and date in Day Book"
                    style={{ height: "36px", padding: "0 16px", background: "#fff", color: "#2f52c4", border: "1px solid #2f52c4", borderRadius: "8px", fontSize: "13px", fontWeight: 600, cursor: posting ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)" }}>
                    {posting ? "Checking…" : "Retry as new after Tally check"}
                  </button>
                )}
                {isPostingToTally && !canRecoverStalledPost && (
                  <span style={{ fontSize: "12px", color: "#1d4ed8" }}>Tally posting is in progress. Recovery becomes available after five minutes if it remains unresolved.</span>
                )}

                {(isApproved || approveSuccess) && (
                  <span style={{ display: "flex", alignItems: "center", gap: "6px", fontSize: "13px", color: "#059669", fontWeight: 500 }}>
                    <CheckCircle size={15} color="#059669" /> Approved
                  </span>
                )}

                {postSuccess && (
                  <span style={{ display: "flex", alignItems: "center", gap: "6px", fontSize: "13px", color: "#059669", fontWeight: 500 }}>
                    <CheckCircle size={15} color="#059669" /> Posted to Tally
                  </span>
                )}
              </div>
            </div>

            {isVerificationFailed && voucher.tally_verification && (
              <div style={{ display: "flex", flexDirection: "column", gap: "7px", padding: "12px 16px", background: "#fff7ed", border: "1px solid #fdba74", borderRadius: "8px" }}>
                <span style={{ fontSize: "13px", fontWeight: 600, color: "#9a3412" }}>Tally read-back details</span>
                {voucher.tally_verification.reason && <span style={{ fontSize: "13px", color: "#9a3412" }}>{voucher.tally_verification.reason}</span>}
                {voucher.tally_verification.checks && (() => {
                  const failed = Object.entries(voucher.tally_verification.checks).filter(([, passed]) => !passed).map(([name]) => name.replace(/_/g, " "));
                  return <span style={{ fontSize: "13px", color: "#9a3412" }}>{failed.length ? `Failed checks: ${failed.join(", ")}` : "The saved read-back result has no failed-check details."}</span>;
                })()}
                {voucher.tally_voucher_id && <span style={{ fontSize: "12px", color: "#7c2d12" }}>Saved Tally voucher ID: {voucher.tally_voucher_id}</span>}
              </div>
            )}

            {reviewFlags.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: "8px", padding: "12px 16px", background: "#fffbeb", border: "1px solid #fcd34d", borderRadius: "8px" }}>
                <span style={{ fontSize: "13px", fontWeight: 600, color: "#92400e" }}>Review before posting ({reviewFlags.length})</span>
                {reviewFlags.map((f, i) => (
                  <span key={i} style={{ fontSize: "13px", color: "#92400e" }}>{f.message}</span>
                ))}
              </div>
            )}

            {/* Voucher Info */}
            <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", overflow: "hidden" }}>
              <div style={{ padding: "14px 20px", borderBottom: "1px solid #e3e8f2" }}>
                <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952" }}>Voucher Information</span>
              </div>
              <div style={{ padding: "20px 24px", display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 220px), 1fr))", gap: "20px" }}>
                <FieldRow label="Voucher ID" value={voucher.id} />
                <FieldRow label="Client" value={clientName} />
                <FieldRow label="Type" value={voucher.voucher_type || voucher.type} />
                <FieldRow label="Amount (AED)" value={formattedAmount} />
                <FieldRow label="Date" value={voucher.voucher_date || voucher.date} />
                <FieldRow label="Reference No." value={voucher.reference_number || voucher.reference} />
              </div>
              {voucher.narration && (
                <div style={{ padding: "0 24px 20px" }}>
                  {!editingNarration ? <>
                    <FieldRow label="Narration" value={voucher.narration} />
                    {!["cancelled_in_tally", "rejected"].includes(voucher.status) && <button onClick={() => setEditingNarration(true)} style={{ marginTop: "8px", border: "1px solid #e5e5e5", background: "#fff", borderRadius: "6px", padding: "5px 10px", cursor: "pointer" }}>Edit narration</button>}
                  </> : <div style={{ display: "grid", gap: "8px" }}>
                    <textarea value={narrationDraft} onChange={e => setNarrationDraft(e.target.value)} rows={3} style={{ width: "100%", border: "1px solid #e5e5e5", borderRadius: "7px", padding: "8px", font: "inherit" }} />
                    <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", gap: "8px", alignItems: "center" }}>
                      <button onClick={saveNarration} disabled={savingNarration} style={{ border: "none", background: "#2f52c4", color: "#fff", borderRadius: "6px", padding: "7px 12px", cursor: "pointer" }}>{savingNarration ? "Saving…" : "Save narration"}</button>
                      <button onClick={() => { setEditingNarration(false); setNarrationDraft(voucher.narration || ""); }} style={{ border: "1px solid #e5e5e5", background: "#fff", borderRadius: "6px", padding: "7px 12px", cursor: "pointer" }}>Cancel</button>
                      {narrationError && <span style={{ color: "#dc2626", fontSize: "12px" }}>{narrationError}</span>}
                    </div>
                    {isPosted && <span style={{ color: "#b45309", fontSize: "12px" }}>Save the correction, then use Re-post to Tally to update the posted voucher.</span>}
                  </div>}
                </div>
              )}
            </div>

            {/* Credit note: link to the invoice it reverses */}
            {(voucher.voucher_type || voucher.type || "").toLowerCase().includes("credit note") && (
              <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", overflow: "hidden" }}>
                <div style={{ padding: "14px 20px", borderBottom: "1px solid #e3e8f2" }}>
                  <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952" }}>Credit Note Reference</span>
                </div>
                <div style={{ padding: "20px 24px", display: "flex", gap: "10px", alignItems: "flex-end", flexWrap: "wrap" }}>
                  <div style={{ display: "flex", flexDirection: "column", gap: "4px", flex: 1, minWidth: "220px" }}>
                    <label style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>Reverses invoice</label>
                    <input
                      value={refInvoice || voucher.reference_invoice || ""}
                      onChange={e => { setRefInvoice(e.target.value); setRefSuccess(false); }}
                      placeholder="INV-2026-0401"
                      style={{ height: "36px", border: "1px solid #e5e5e5", borderRadius: "8px", padding: "0 10px", fontSize: "13.5px" }}
                    />
                  </div>
                  <button
                    disabled={savingRef || !(refInvoice || voucher.reference_invoice || "").trim()}
                    onClick={async () => {
                      const value = (refInvoice || voucher.reference_invoice || "").trim();
                      setSavingRef(true); setRefError(""); setRefSuccess(false);
                      try {
                        const res = await fetch(`${API}/api/v1/vouchers/${id}/reference-invoice`, {
                          method: "PUT",
                          headers: { "Content-Type": "application/json", ...authH() },
                          body: JSON.stringify({ reference_invoice: value }),
                        });
                        if (!res.ok) throw new Error(`Error ${res.status}`);
                        setVoucher((prev: any) => ({ ...prev, reference_invoice: value }));
                        setRefSuccess(true);
                      } catch (e: any) {
                        setRefError(e?.message || "Could not save the invoice reference");
                      } finally {
                        setSavingRef(false);
                      }
                    }}
                    style={{ height: "36px", padding: "0 16px", borderRadius: "8px", border: "none", background: "#192952", color: "#ffffff", fontSize: "13px", fontWeight: 500, cursor: "pointer" }}
                  >
                    {savingRef ? "Saving…" : "Save reference"}
                  </button>
                  {refSuccess && <span style={{ fontSize: "13px", color: "#059669", fontWeight: 500 }}>Saved</span>}
                  {refError && <span style={{ fontSize: "13px", color: "#dc2626" }}>{refError}</span>}
                </div>
              </div>
            )}

            {/* Ledger Entries */}
            <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", overflow: "hidden" }}>
              <div style={{ padding: "14px 20px", borderBottom: "1px solid #e3e8f2", display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                  <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952" }}>Ledger Entries</span>
                  {entries.length > 0 && (
                    <span style={{
                      fontSize: "11px", fontWeight: 600, padding: "2px 8px", borderRadius: "9999px",
                      background: balanced ? "#d1fae5" : "#fef3c7",
                      color: balanced ? "#059669" : "#b45309",
                    }}>
                      {balanced ? "Balanced ✓" : `DR ${totalDebit.toFixed(2)} / CR ${totalCredit.toFixed(2)}`}
                    </span>
                  )}
                </div>
                {canEditEntries && (
                  <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
                    <button onClick={addRow}
                      style={{ height: "30px", padding: "0 12px", background: "#f5f5f5", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "12px", fontWeight: 600, color: "#525252", cursor: "pointer", display: "flex", alignItems: "center", gap: "5px", fontFamily: "var(--font-family-sans)" }}
                      onMouseEnter={e => (e.currentTarget.style.background = "#e3e8f2")}
                      onMouseLeave={e => (e.currentTarget.style.background = "#f5f5f5")}
                    >
                      <Plus size={12} /> Add Row
                    </button>
                    <button onClick={handleSaveEntries} disabled={savingEntries}
                      style={{ height: "30px", padding: "0 14px", background: savingEntries ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12px", fontWeight: 600, cursor: savingEntries ? "not-allowed" : "pointer", display: "flex", alignItems: "center", gap: "5px", fontFamily: "var(--font-family-sans)" }}
                      onMouseEnter={e => { if (!savingEntries) e.currentTarget.style.background = "#2444a8"; }}
                      onMouseLeave={e => { if (!savingEntries) e.currentTarget.style.background = "#2f52c4"; }}
                    >
                      {savingEntries ? <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} /> : <Save size={12} />}
                      {savingEntries ? "Saving…" : "Save Entries"}
                    </button>
                  </div>
                )}
              </div>

              {/* Save feedback */}
              {saveEntriesSuccess && (
                <div style={{ margin: "10px 20px 0", display: "flex", alignItems: "center", gap: "8px", padding: "10px 14px", background: "#d1fae5", border: "1px solid #6ee7b7", borderRadius: "7px" }}>
                  <CheckCircle size={13} color="#059669" />
                  <span style={{ fontSize: "12.5px", color: "#059669", fontWeight: 500 }}>Entries saved successfully.</span>
                </div>
              )}
              {saveEntriesError && (
                <div style={{ flexWrap: "wrap", minWidth: 0,  margin: "10px 20px 0", display: "flex", alignItems: "center", gap: "8px", padding: "10px 14px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "7px" }}>
                  <AlertCircle size={13} color="#dc2626" />
                  <span style={{ fontSize: "12.5px", color: "#dc2626" }}>{saveEntriesError}</span>
                  <button onClick={() => setSaveEntriesError("")} style={{ marginLeft: "auto", fontSize: "12px", color: "#525252", background: "none", border: "none", cursor: "pointer" }}>✕</button>
                </div>
              )}

              <div style={{ padding: "16px 20px", minWidth: 0 }}>
                <div style={{ width: "100%", overflowX: "auto", overscrollBehaviorX: "contain" }}>
                <div style={{ minWidth: 800 }}>
                {/* Table header */}
                <div style={{ display: "grid", gridTemplateColumns: "minmax(220px, 1fr) 80px 110px 75px 100px 120px 32px", gap: "6px", marginBottom: "6px", padding: "0 4px" }}>
                  <span style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>Ledger Name</span>
                  <span style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>Dr / Cr</span>
                  <span style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>Amount (AED)</span>
                  <span style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>VAT</span>
                  <span style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>Bill ref</span>
                  <span style={{ fontSize: "11px", fontWeight: 600, color: "#5a6b89", textTransform: "uppercase", letterSpacing: "0.05em" }}>Cost centre</span>
                  <span />
                </div>

                {/* Entry rows */}
                {entries.length === 0 && (
                  <div style={{ padding: "24px 0", textAlign: "center", color: "#5a6b89", fontSize: "13px" }}>
                    No entries yet. Click <strong>Add Row</strong> to begin.
                  </div>
                )}

                {entries.map((entry, idx) => (
                  <div key={idx} style={{ display: "grid", gridTemplateColumns: "minmax(220px, 1fr) 80px 110px 75px 100px 120px 32px", gap: "6px", marginBottom: "7px", alignItems: "center" }}>
                    {/* Ledger name — picks from master, falls back to free text */}
                    <div style={{ position: "relative" }}>
                      <input
                        list={`ledger-list-${idx}`}
                        type="text"
                        value={entry.ledger_name}
                        onChange={e => {
                          const val = e.target.value;
                          // if user picks from list, store tally_name as ledger_name
                          const matched = ledgers.find(l => l.name === val || l.tally_name === val);
                          updateEntry(idx, "ledger_name", matched ? matched.tally_name : val);
                        }}
                        placeholder={ledgers.length ? "Select or type ledger…" : "e.g. Cash, Sales A/c"}
                        disabled={!canEditEntries}
                        style={{ width: "100%", height: "34px", padding: "0 10px", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "13px", fontFamily: "var(--font-family-sans)", background: canEditEntries ? "#fff" : "#f9f9f9", color: "#192952", outline: "none", boxSizing: "border-box" }}
                        onFocus={e => { e.currentTarget.style.borderColor = "#2f52c4"; }}
                        onBlur={e => { e.currentTarget.style.borderColor = "#e0e0e0"; }}
                      />
                      <datalist id={`ledger-list-${idx}`}>
                        {ledgers.map(l => (
                          <option key={l.id} value={l.name} label={l.tally_name !== l.name ? `→ ${l.tally_name}` : undefined} />
                        ))}
                      </datalist>
                    </div>

                    {/* DR / CR toggle */}
                    <div style={{ display: "flex", border: "1px solid #e0e0e0", borderRadius: "7px", overflow: "hidden", height: "34px" }}>
                      <button
                        onClick={() => canEditEntries && updateEntry(idx, "is_debit", true)}
                        style={{ flex: 1, border: "none", fontSize: "12px", fontWeight: 600, cursor: canEditEntries ? "pointer" : "default", fontFamily: "var(--font-family-sans)", background: entry.is_debit ? "#dbeafe" : "#fff", color: entry.is_debit ? "#1d4ed8" : "#5a6b89", transition: "background 0.15s" }}
                      >DR</button>
                      <button
                        onClick={() => canEditEntries && updateEntry(idx, "is_debit", false)}
                        style={{ flex: 1, border: "none", borderLeft: "1px solid #e0e0e0", fontSize: "12px", fontWeight: 600, cursor: canEditEntries ? "pointer" : "default", fontFamily: "var(--font-family-sans)", background: !entry.is_debit ? "#dcfce7" : "#fff", color: !entry.is_debit ? "#16a34a" : "#5a6b89", transition: "background 0.15s" }}
                      >CR</button>
                    </div>

                    {/* Amount */}
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      value={entry.amount || ""}
                      onChange={e => updateEntry(idx, "amount", parseFloat(e.target.value) || 0)}
                      placeholder="0.00"
                      disabled={!canEditEntries}
                      style={{ height: "34px", padding: "0 10px", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "13px", fontFamily: "var(--font-family-sans)", background: canEditEntries ? "#fff" : "#f9f9f9", color: "#192952", outline: "none", textAlign: "right" }}
                      onFocus={e => { e.currentTarget.style.borderColor = "#2f52c4"; }}
                      onBlur={e => { e.currentTarget.style.borderColor = "#e0e0e0"; }}
                    />

                    {/* VAT Amount */}
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      value={entry.vat_amount || ""}
                      onChange={e => updateEntry(idx, "vat_amount", parseFloat(e.target.value) || 0)}
                      placeholder="VAT"
                      disabled={!canEditEntries}
                      style={{ height: "34px", padding: "0 8px", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "12px", fontFamily: "var(--font-family-sans)", background: canEditEntries ? "#fff" : "#f9f9f9", color: "#192952", outline: "none", textAlign: "right" }}
                      onFocus={e => { e.currentTarget.style.borderColor = "#2f52c4"; }}
                      onBlur={e => { e.currentTarget.style.borderColor = "#e0e0e0"; }}
                    />

                    {/* Bill Ref */}
                    <input
                      type="text"
                      value={entry.bill_ref || ""}
                      onChange={e => updateEntry(idx, "bill_ref", e.target.value)}
                      placeholder="Bill ref"
                      disabled={!canEditEntries}
                      style={{ height: "34px", padding: "0 8px", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "12px", fontFamily: "var(--font-family-sans)", background: canEditEntries ? "#fff" : "#f9f9f9", color: "#192952", outline: "none" }}
                      onFocus={e => { e.currentTarget.style.borderColor = "#2f52c4"; }}
                      onBlur={e => { e.currentTarget.style.borderColor = "#e0e0e0"; }}
                    />

                    {/* Delete */}
                    <input aria-label="Cost centre" value={entry.cost_centre || ""} disabled={!canEditEntries} onChange={e => updateEntry(idx, "cost_centre", e.target.value)} placeholder="Cost centre" style={{ height: "34px", border: "1px solid #ddd", borderRadius: 7, padding: 8, minWidth: 0 }} />

                    {canEditEntries ? (
                      <button onClick={() => removeRow(idx)}
                        style={{ width: "32px", height: "32px", display: "flex", alignItems: "center", justifyContent: "center", background: "none", border: "1px solid #e0e0e0", borderRadius: "7px", cursor: "pointer", color: "#5a6b89" }}
                        onMouseEnter={e => { e.currentTarget.style.borderColor = "#fca5a5"; e.currentTarget.style.color = "#dc2626"; }}
                        onMouseLeave={e => { e.currentTarget.style.borderColor = "#e0e0e0"; e.currentTarget.style.color = "#5a6b89"; }}
                      >
                        <Trash2 size={13} />
                      </button>
                    ) : <div />}
                  </div>
                ))}

                {/* Totals row */}
                {entries.length > 0 && (
                  <div style={{ display: "grid", gridTemplateColumns: "minmax(220px, 1fr) 80px 110px 75px 100px 120px 32px", gap: "6px", marginTop: "10px", paddingTop: "10px", borderTop: "2px solid #e3e8f2" }}>
                    <span style={{ fontSize: "12px", fontWeight: 700, color: "#525252", textAlign: "right", paddingRight: "8px" }}>Total</span>
                    <span />
                    <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", justifyContent: "space-between", padding: "0 4px", fontSize: "12px", fontWeight: 700 }}>
                      <span style={{ color: "#1d4ed8" }}>DR {totalDebit.toFixed(2)}</span>
                      <span style={{ color: "#16a34a" }}>CR {totalCredit.toFixed(2)}</span>
                    </div>
                    <span />
                  </div>
                )}

                {!canEditEntries && (
                  <p style={{ fontSize: "12px", color: "#5a6b89", marginTop: "12px" }}>
                    Entries are locked — this voucher has been posted to Tally.
                  </p>
                )}
                </div>
                </div>
              </div>
            </div>

            <TradingEditor key={voucher.id} voucher={voucher} onSaved={setVoucher} onDirtyChange={setTradingDirty} />

            {/* Source document link */}
            {(voucher.document_id || voucher.source_document_id) && (
              <div style={{ flexWrap: "wrap", minWidth: 0,  background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", padding: "16px 24px", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                <div>
                  <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952" }}>Source Document</span>
                  <p style={{ fontSize: "12px", color: "#5a6b89", marginTop: "2px" }}>This voucher was created from an extracted document</p>
                </div>
                <button
                  onClick={() => router.push(`/documents/${voucher.document_id || voucher.source_document_id}`)}
                  style={{ height: "32px", padding: "0 14px", background: "#eaf0fb", color: "#2f52c4", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
                  onMouseEnter={e => (e.currentTarget.style.background = "#dde0fb")}
                  onMouseLeave={e => (e.currentTarget.style.background = "#eaf0fb")}
                >View Document</button>
              </div>
            )}
          </>
        )}
      </div>

      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}

export default function VoucherDetailPageWrapper() {
  return (
    <Suspense fallback={<div style={{ display: "flex", alignItems: "center", justifyContent: "center", minHeight: "100vh" }}><Loader2 size={20} color="#2f52c4" style={{ animation: "spin 1s linear infinite" }} /><style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style></div>}>
      <VoucherDetailPage />
    </Suspense>
  );
}
