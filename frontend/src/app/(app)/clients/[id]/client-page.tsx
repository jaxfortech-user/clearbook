"use client"
import ManualVoucherModal from "@/components/ManualVoucherModal";

import { Suspense } from "react";
import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { Topbar } from "@/components/layout/topbar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  ArrowLeft, Building2, FileText, Receipt,
  Phone, Mail, MapPin, Calendar, AlertCircle, Loader2,
  Plug, CheckCircle, Wifi, WifiOff, ClipboardList, Plus, ChevronDown, ChevronRight, Trash2
} from "lucide-react";
import {
  getClientById, getClientDocuments, getClientVouchers,
  approveVoucher, updateTallyMapping, testTallyConnection,
  getPeriods, createPeriod, tickChecklistItem, getVatReturn, updateVatReturn,
  getLedgers, createLedger, updateLedger, deleteLedger, getOutstanding, settleVoucher,
  deleteClient, postOpeningBalances,
  type Client, type Document, type Voucher, type Period, type PeriodChecklistItem, type VATReturn, type Ledger, type OutstandingVoucher,
  type OpeningLinePayload
} from "@/lib/api";

type Tab = "overview" | "documents" | "vouchers" | "tally" | "periods" | "ledgers" | "outstanding";

type OpeningRow = { ledger: string; group: string; type: "debit" | "credit"; amount: string };

const OPENING_GROUPS = [
  "Bank Accounts", "Cash-in-Hand", "Capital Account", "Sundry Debtors", "Sundry Creditors",
  "Stock-in-Hand", "Fixed Assets", "Loans (Liability)", "Current Assets", "Current Liabilities",
];

const statusVariant: Record<string, "success" | "warning" | "default"> = {
  active: "success", pending: "warning", inactive: "default",
};

const docStatusVariant: Record<string, "success" | "warning" | "default"> = {
  verified: "success", review: "warning", pending: "default",
};

const voucherStatusVariant: Record<string, "success" | "warning" | "danger" | "default"> = {
  approved: "success", pending: "warning", rejected: "danger",
};

function InfoRow({ label, value, mono }: { label: string; value?: string; mono?: boolean }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
      <span style={{ fontSize: "11px", color: "#a3a3a3", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>{label}</span>
      <span style={{ fontSize: "13px", color: value ? "#0a0a0a" : "#d4d4d4", fontFamily: mono ? "monospace" : undefined }}>
        {value || "â€”"}
      </span>
    </div>
  );
}

function ErrorBox({ message }: { message: string }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "12px 16px", background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: "8px" }}>
      <AlertCircle size={14} color="#dc2626" />
      <span style={{ fontSize: "13px", color: "#dc2626" }}>{message}</span>
    </div>
  );
}

function ClientDetailInner() {
  const params = useParams();
  const router = useRouter();
  const id = params.id as string;

  const [tab, setTab] = useState<Tab>("overview");
  const [periods, setPeriods] = useState<Period[]>([]);
  const [periodsLoading, setPeriodsLoading] = useState(false);
  const [expandedPeriod, setExpandedPeriod] = useState<string | null>(null);
  const [showNewPeriod, setShowNewPeriod] = useState(false)
  const [showManualVoucher, setShowManualVoucher] = useState(false);
  const [newPeriodStart, setNewPeriodStart] = useState("");
  const [newPeriodEnd, setNewPeriodEnd] = useState("");
  const [newPeriodLabel, setNewPeriodLabel] = useState("");
  const [newPeriodVat, setNewPeriodVat] = useState(false);
  const [newPeriodSaving, setNewPeriodSaving] = useState(false);
  const [vatReturns, setVatReturns] = useState<Record<string, VATReturn>>({});
  const [vatSaving, setVatSaving] = useState(false);
  const [ledgers, setLedgers] = useState<Ledger[]>([]);
  const [ledgersLoading, setLedgersLoading] = useState(false);
  const [editingLedger, setEditingLedger] = useState<Ledger | null>(null);
  const [showAddLedger, setShowAddLedger] = useState(false);
  const [newLedger, setNewLedger] = useState({ name: "", tally_name: "", group: "" });
  const [outstanding, setOutstanding] = useState<OutstandingVoucher[]>([]);
  const [outstandingLoading, setOutstandingLoading] = useState(false);
  const [settlingId, setSettlingId] = useState<string | null>(null);
  const [settleRef, setSettleRef] = useState("");
  const [client, setClient] = useState<Client | null>(null);
  const [documents, setDocuments] = useState<Document[]>([]);
  const [vouchers, setVouchers] = useState<Voucher[]>([]);
  const [clientError, setClientError] = useState("");
  const [docsError, setDocsError] = useState("");
  const [vouchersError, setVouchersError] = useState("");
  const [loading, setLoading] = useState(true);
  const [docsLoading, setDocsLoading] = useState(false);
  const [vouchersLoading, setVouchersLoading] = useState(false);

  // Tally mapping state
  const [tallyHost, setTallyHost] = useState("localhost");
  const [tallyPort, setTallyPort] = useState("9000");
  const [tallyCompany, setTallyCompany] = useState("");
  const [tallyEduMode, setTallyEduMode] = useState(false);
  const [tallySaving, setTallySaving] = useState(false);
  const [tallySaved, setTallySaved] = useState(false);
  const [tallyTesting, setTallyTesting] = useState(false);
  const [tallyTestResult, setTallyTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [tallyError, setTallyError] = useState("");
  const [mastersPushing, setMastersPushing] = useState(false);
  const [mastersResult, setMastersResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [openingBooksBegin, setOpeningBooksBegin] = useState("");
  const [openingRows, setOpeningRows] = useState<OpeningRow[]>([
    { ledger: "", group: "Bank Accounts", type: "debit", amount: "" },
    { ledger: "Cash", group: "Cash-in-Hand", type: "debit", amount: "" },
    { ledger: "Capital", group: "Capital Account", type: "credit", amount: "" },
  ]);
  const [openingPosting, setOpeningPosting] = useState(false);
  const [openingError, setOpeningError] = useState("");
  const [openingResult, setOpeningResult] = useState("");

  useEffect(() => {
    setLoading(true);
    getClientById(id)
      .then(c => {
        setClient(c);
        if (c.tally_host) setTallyHost(c.tally_host);
        if (c.tally_port) setTallyPort(String(c.tally_port));
        if (c.tally_company) setTallyCompany(c.tally_company);
        if (c.tally_edu_mode) setTallyEduMode(c.tally_edu_mode);
      })
      .catch(e => setClientError(e.message || "Failed to load client"))
      .finally(() => setLoading(false));
  }, [id]);

  async function handleDeleteClient() {
    setDeleting(true);
    try {
      await deleteClient(id);
      router.push("/clients");
    } catch (e: unknown) {
      alert(e instanceof Error ? e.message : "Failed to delete company");
      setDeleting(false);
      setShowDeleteConfirm(false);
    }
  }

  async function handleSaveTally() {
    if (!tallyCompany.trim()) { setTallyError("Company name is required."); return; }
    setTallyError(""); setTallySaving(true);
    try {
      const updated = await updateTallyMapping(id, {
        tally_host: tallyHost.trim() || "localhost",
        tally_port: parseInt(tallyPort) || 9000,
        tally_company: tallyCompany.trim(),
        tally_edu_mode: tallyEduMode,
      });
      setClient(updated);
      // Masters sync runs on save; show what it did
      if (updated.masters) {
        const m = updated.masters;
        if (m.error) setMastersResult({ ok: false, message: `Masters sync failed: ${m.error}` });
        else if (m.tally_connected === false) setMastersResult({ ok: true, message: `${m.db_seeded ?? 0} ledgers saved to Clearbook. Connect TallyPrime connector to sync with Tally.` });
        else if (m.errors?.length) setMastersResult({ ok: false, message: `${m.created ?? 0} created, ${m.already_exists ?? 0} already exist. ${m.errors.length} failed: ${m.errors.slice(0, 3).join("; ")}` });
        else setMastersResult({ ok: true, message: `${m.created ?? 0} created, ${m.already_exists ?? 0} already exist in Tally` });
      }
      setTallySaved(true);
      setTimeout(() => setTallySaved(false), 3000);
    } catch (e: unknown) {
      setTallyError(e instanceof Error ? e.message : "Failed to save Tally mapping.");
    } finally {
      setTallySaving(false);
    }
  }

  async function handleOpeningPost() {
    setOpeningError(""); setOpeningResult("");
    if (!openingBooksBegin) { setOpeningError("Enter the books-beginning date."); return; }
    const lines: OpeningLinePayload[] = [];
    for (const r of openingRows) {
      if (!r.ledger.trim() && !r.amount.trim()) continue; // blank row
      const amt = parseFloat(r.amount);
      if (!r.ledger.trim() || !r.group.trim() || !(amt > 0)) {
        setOpeningError("Each line needs a ledger name, a group and an amount above zero.");
        return;
      }
      lines.push({ ledger: r.ledger.trim(), group: r.group, type: r.type, amount: amt });
    }
    if (lines.length < 2) { setOpeningError("Enter at least two lines."); return; }
    const debit = lines.filter(l => l.type === "debit").reduce((s, l) => s + l.amount, 0);
    const credit = lines.filter(l => l.type === "credit").reduce((s, l) => s + l.amount, 0);
    if (Math.abs(debit - credit) > 0.005) {
      setOpeningError(`Debits (${debit.toFixed(2)}) must equal credits (${credit.toFixed(2)}).`);
      return;
    }
    if (!window.confirm(`Post opening balances of AED ${debit.toFixed(2)} to ${client?.tally_company}? This can only be done once.`)) return;
    setOpeningPosting(true);
    try {
      const res = await postOpeningBalances(id, {
        books_begin: openingBooksBegin,
        lines,
        narration: "Opening balances - books beginning",
      });
      setClient(c => (c ? { ...c, opening_balances_posted_at: new Date().toISOString() } : c));
      setOpeningResult(`Posted to ${res.company} from ${res.books_begin}: AED ${res.total.toFixed(2)}`);
    } catch (e: unknown) {
      setOpeningError(e instanceof Error ? e.message : "Failed to post opening balances.");
    } finally {
      setOpeningPosting(false);
    }
  }

  async function handlePushMasters() {
    setMastersResult(null)
    setMastersPushing(true)
    try {
      const res = await fetch(
        `${process.env.NEXT_PUBLIC_API_URL}/api/v1/tally-masters/push-standard?client_id=${id}`,
        { method: "POST", headers: { Authorization: `Bearer ${localStorage.getItem("clearbook_token")}` } }
      )
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || "Push failed")
      let msg: string
      if (!data.tally_connected) {
        msg = `${data.db_seeded} ledgers saved to Clearbook. Connect TallyPrime connector to sync with Tally.`
      } else {
        msg = `${data.created} created, ${data.already_exists} already exist in Tally`
        if (data.db_seeded > 0) msg += ` (+${data.db_seeded} in Clearbook)`
        if (data.errors?.length) {
          msg += `. ${data.errors.length} failed: ${data.errors.slice(0, 3).join("; ")}`
          setMastersResult({ ok: false, message: msg })
          return
        }
      }
      setMastersResult({ ok: true, message: msg })
    } catch (e) {
      setMastersResult({ ok: false, message: e instanceof Error ? e.message : "Failed." })
    } finally {
      setMastersPushing(false)
    }
  }

  async function handleTestTally() {
    setTallyError(""); setTallyTestResult(null); setTallyTesting(true);
    try {
      const res = await testTallyConnection(id);
      if (res.connected) {
        const companies = res.company_list?.length ? ` Companies: ${res.company_list.join(", ")}` : "";
        setTallyTestResult({ ok: true, message: `Connected to Tally successfully.${companies}` });
      } else {
        setTallyTestResult({ ok: false, message: res.error || "Connection failed." });
      }
    } catch (e: unknown) {
      setTallyTestResult({ ok: false, message: e instanceof Error ? e.message : "Could not reach Tally." });
    } finally {
      setTallyTesting(false);
    }
  }


  async function handleApprove(vid: string) {
    try {
      const updated = await approveVoucher(vid);
      setVouchers(prev => prev.map(v => v.id === vid ? updated : v));
    } catch {
      setVouchers(prev => prev.map(v => v.id === vid ? { ...v, status: "approved" as const } : v));
    }
  }

  async function handleCreatePeriod() {
    if (!newPeriodStart || !newPeriodEnd) return;
    setNewPeriodSaving(true);
    try {
      const p = await createPeriod({
        client_id: id,
        period_start: newPeriodStart,
        period_end: newPeriodEnd,
        label: newPeriodLabel || undefined,
        is_vat_period: newPeriodVat,
      });
      setPeriods((prev: any[]) => [p, ...prev]);
      setShowNewPeriod(false);
      setNewPeriodStart(""); setNewPeriodEnd(""); setNewPeriodLabel(""); setNewPeriodVat(false);
    } catch { /* ignore */ }
    finally { setNewPeriodSaving(false); }
  }

  async function loadLedgers() {
    setLedgersLoading(true);
    try { setLedgers(await getLedgers()); } catch {} finally { setLedgersLoading(false); }
  }

  async function loadOutstanding() {
    if (!client) return;
    setOutstandingLoading(true);
    try { setOutstanding(await getOutstanding(client.id)); } catch {} finally { setOutstandingLoading(false); }
  }

  async function handleAddLedger() {
    if (!newLedger.name || !newLedger.tally_name) return;
    const l = await createLedger(newLedger);
    setLedgers(prev => [...prev, l]);
    setShowAddLedger(false);
    setNewLedger({ name: "", tally_name: "", group: "" });
  }

  async function handleDeleteLedger(id: string) {
    await deleteLedger(id);
    setLedgers(prev => prev.filter(l => l.id !== id));
  }

  async function handleSettle(v: OutstandingVoucher) {
    if (!settleRef.trim()) return;
    await settleVoucher(v.id, { settled_ref: settleRef });
    setOutstanding(prev => prev.filter(x => x.id !== v.id));
    setSettlingId(null);
    setSettleRef("");
  }

  async function loadVatReturn(period: Period) {
    if (!period.is_vat_period) return;
    if (vatReturns[period.id]) return;
    try {
      const vr = await getVatReturn(period.id);
      setVatReturns(prev => ({ ...prev, [period.id]: vr }));
    } catch {}
  }

  async function handleUpdateVat(periodId: string, field: string, value: number) {
    setVatSaving(true);
    try {
      const updated = await updateVatReturn(periodId, { [field]: value });
      setVatReturns(prev => ({ ...prev, [periodId]: updated }));
    } catch {} finally { setVatSaving(false); }
  }

  async function handleTickItem(periodId: string, itemKey: string, currentStatus: string) {
    const nextStatus = currentStatus === "COMPLETE" ? "PENDING" : "COMPLETE";
    try {
      const updated = await tickChecklistItem(periodId, itemKey, nextStatus) as PeriodChecklistItem;
      setPeriods((prev: any[]) => prev.map((p: any) =>
        p.id === periodId
          ? { ...p, checklist: p.checklist.map((i: PeriodChecklistItem) => i.item_key === itemKey ? { ...i, ...updated } : i) }
          : p
      ));
    } catch { /* ignore */ }
  }

  const tabs: { key: Tab; label: string; icon: React.ReactNode }[] = [
    { key: "overview", label: "Overview", icon: <Building2 size={13} /> },
    { key: "documents", label: "Documents", icon: <FileText size={13} /> },
    { key: "vouchers", label: "Vouchers", icon: <Receipt size={13} /> },
    { key: "tally", label: "Tally", icon: <Plug size={13} /> },
    { key: "periods", label: "Periods", icon: <ClipboardList size={13} /> },
  ];

  if (loading) {
    return (
      <div style={{ minHeight: "100vh", background: "#fafafa", display: "flex", alignItems: "center", justifyContent: "center" }}>
        <Loader2 size={20} color="#5266eb" style={{ animation: "spin 1s linear infinite" }} />
        <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
      </div>
    );
  }

  if (clientError) {
    return (
      <div style={{ minHeight: "100vh", background: "#fafafa" }}>
        <Topbar title="Client Detail" />
        <div style={{ padding: "24px 28px" }}>
          <button onClick={() => router.back()} style={{ display: "flex", alignItems: "center", gap: "6px", fontSize: "13px", color: "#525252", background: "none", border: "none", cursor: "pointer", padding: 0, marginBottom: "16px" }}>
            <ArrowLeft size={14} /> Back to Clients
          </button>
          <ErrorBox message={clientError} />
        </div>
      </div>
    );
  }

  return (
    <div style={{ minHeight: "100vh", background: "#fafafa" }}>
      <Topbar
        title={client?.name ?? "Client Detail"}
        subtitle={client?.trn ? `TRN: ${client.trn}` : undefined}
        actions={
          client && (
            <Badge variant={statusVariant[client.status] ?? "default"}>
              {client.status}
            </Badge>
          )
        }
      />

      <div style={{ padding: "20px 28px", display: "flex", flexDirection: "column", gap: "16px" }}>

        {/* Back + Delete */}
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <button
            onClick={() => router.push("/clients")}
            style={{ display: "flex", alignItems: "center", gap: "6px", fontSize: "13px", color: "#525252", background: "none", border: "none", cursor: "pointer", padding: 0 }}
            onMouseEnter={e => (e.currentTarget.style.color = "#0a0a0a")}
            onMouseLeave={e => (e.currentTarget.style.color = "#525252")}
          >
            <ArrowLeft size={14} /> Back to Clients
          </button>
          {client && (
            <button
              onClick={() => setShowDeleteConfirm(true)}
              style={{ display: "flex", alignItems: "center", gap: "6px", height: "30px", padding: "0 12px", background: "none", border: "1px solid #ebebeb", borderRadius: "7px", fontSize: "12px", color: "#a3a3a3", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
              onMouseEnter={e => { e.currentTarget.style.background = "#fef2f2"; e.currentTarget.style.borderColor = "#fca5a5"; e.currentTarget.style.color = "#dc2626"; }}
              onMouseLeave={e => { e.currentTarget.style.background = "none"; e.currentTarget.style.borderColor = "#ebebeb"; e.currentTarget.style.color = "#a3a3a3"; }}
            >
              <Trash2 size={12} /> Delete Company
            </button>
          )}
        </div>

        {/* Tabs */}
        <div style={{ display: "flex", gap: "2px", background: "#f0f0f0", padding: "3px", borderRadius: "10px", width: "fit-content" }}>
          {tabs.map(t => (
            <button
              key={t.key}
              onClick={() => setTab(t.key)}
              style={{
                display: "flex", alignItems: "center", gap: "5px",
                padding: "6px 14px", borderRadius: "7px", border: "none", cursor: "pointer",
                fontSize: "12.5px", fontWeight: tab === t.key ? 600 : 400,
                color: tab === t.key ? "#0a0a0a" : "#737373",
                background: tab === t.key ? "#ffffff" : "transparent",
                boxShadow: tab === t.key ? "0 1px 3px rgba(0,0,0,0.08)" : "none",
                transition: "all 0.15s",
                fontFamily: "var(--font-family-sans)",
              }}
            >
              {t.icon} {t.label}
            </button>
          ))}
        </div>

        {/* â”€â”€ OVERVIEW TAB â”€â”€ */}
        {tab === "overview" && client && (
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "16px" }}>

            {/* Company Info */}
            <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", padding: "20px", display: "flex", flexDirection: "column", gap: "16px" }}>
              <div style={{ display: "flex", alignItems: "center", gap: "8px", paddingBottom: "12px", borderBottom: "1px solid #ebebeb" }}>
                <div style={{ width: "32px", height: "32px", borderRadius: "8px", background: "#eef0fd", display: "flex", alignItems: "center", justifyContent: "center" }}>
                  <Building2 size={16} color="#5266eb" />
                </div>
                <span style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>Company Information</span>
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "16px" }}>
                <InfoRow label="Legal Name" value={client.name} />
                <InfoRow label="TRN" value={client.trn} mono />
                <InfoRow label="Entity Type" value={client.type} />
                <InfoRow label="Status" value={client.status} />
                <InfoRow label="Industry" value={client.industry} />
                <InfoRow label="VAT Period" value={client.vatPeriod} />
                <InfoRow label="Registration Date" value={client.registrationDate} />
                <InfoRow label="Last Activity" value={client.lastActivity} />
              </div>
            </div>

            {/* Contact Info */}
            <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", padding: "20px", display: "flex", flexDirection: "column", gap: "16px" }}>
              <div style={{ display: "flex", alignItems: "center", gap: "8px", paddingBottom: "12px", borderBottom: "1px solid #ebebeb" }}>
                <div style={{ width: "32px", height: "32px", borderRadius: "8px", background: "#f0fdf4", display: "flex", alignItems: "center", justifyContent: "center" }}>
                  <Mail size={16} color="#059669" />
                </div>
                <span style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>Contact Details</span>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
                <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                  <div style={{ width: "28px", height: "28px", borderRadius: "7px", background: "#f5f5f5", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                    <Mail size={13} color="#737373" />
                  </div>
                  <div>
                    <p style={{ fontSize: "11px", color: "#a3a3a3", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>Email</p>
                    <p style={{ fontSize: "13px", color: client.email ? "#0a0a0a" : "#d4d4d4" }}>{client.email || "â€”"}</p>
                  </div>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                  <div style={{ width: "28px", height: "28px", borderRadius: "7px", background: "#f5f5f5", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                    <Phone size={13} color="#737373" />
                  </div>
                  <div>
                    <p style={{ fontSize: "11px", color: "#a3a3a3", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>Phone</p>
                    <p style={{ fontSize: "13px", color: client.phone ? "#0a0a0a" : "#d4d4d4" }}>{client.phone || "â€”"}</p>
                  </div>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                  <div style={{ width: "28px", height: "28px", borderRadius: "7px", background: "#f5f5f5", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                    <MapPin size={13} color="#737373" />
                  </div>
                  <div>
                    <p style={{ fontSize: "11px", color: "#a3a3a3", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>Address</p>
                    <p style={{ fontSize: "13px", color: client.address ? "#0a0a0a" : "#d4d4d4" }}>{client.address || "â€”"}</p>
                  </div>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                  <div style={{ width: "28px", height: "28px", borderRadius: "7px", background: "#f5f5f5", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                    <Calendar size={13} color="#737373" />
                  </div>
                  <div>
                    <p style={{ fontSize: "11px", color: "#a3a3a3", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>Contact Person</p>
                    <p style={{ fontSize: "13px", color: client.contactPerson ? "#0a0a0a" : "#d4d4d4" }}>{client.contactPerson || "â€”"}</p>
                  </div>
                </div>
              </div>
            </div>

            {/* Stats row */}
            <div style={{ gridColumn: "span 2", display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: "12px" }}>
              {[
                { label: "Total Documents", value: client.docs?.toString() ?? "0", color: "#5266eb", bg: "#eef0fd" },
                { label: "Pending Vouchers", value: "â€”", color: "#b45309", bg: "#fef3c7" },
                { label: "VAT Status", value: "Up to date", color: "#059669", bg: "#f0fdf4" },
              ].map(stat => (
                <div key={stat.label} style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", padding: "16px 20px" }}>
                  <p style={{ fontSize: "11px", color: "#a3a3a3", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: "6px" }}>{stat.label}</p>
                  <p style={{ fontSize: "22px", fontWeight: 700, color: stat.color }}>{stat.value}</p>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* â”€â”€ DOCUMENTS TAB â”€â”€ */}
        {tab === "documents" && (
          <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", overflow: "hidden" }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "14px 20px", borderBottom: "1px solid #ebebeb" }}>
              <span style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>Documents</span>
              <Button size="sm">Upload Document</Button>
            </div>

            {docsLoading && (
              <div style={{ padding: "40px", display: "flex", justifyContent: "center" }}>
                <Loader2 size={18} color="#5266eb" style={{ animation: "spin 1s linear infinite" }} />
                <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
              </div>
            )}

            {docsError && !docsLoading && (
              <div style={{ padding: "16px" }}>
                <ErrorBox message={docsError} />
              </div>
            )}

            {!docsLoading && !docsError && documents.length === 0 && (
              <div style={{ padding: "48px 20px", textAlign: "center" }}>
                <FileText size={32} color="#d4d4d4" style={{ margin: "0 auto 10px" }} />
                <p style={{ fontSize: "13px", color: "#a3a3a3" }}>No documents uploaded for this client yet.</p>
              </div>
            )}

            {!docsLoading && !docsError && documents.length > 0 && (
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid #ebebeb" }}>
                    {["Document", "Type", "AI Confidence", "Status", "Uploaded", ""].map(h => (
                      <th key={h} style={{ padding: "10px 20px", textAlign: "left", fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase", letterSpacing: "0.05em", whiteSpace: "nowrap" }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {documents.map((doc, i) => (
                    <tr key={doc.id}
                      onClick={() => router.push(`/documents/${doc.id}`)}
                      style={{ borderBottom: i < documents.length - 1 ? "1px solid #ebebeb" : "none", cursor: "pointer" }}
                      onMouseEnter={e => (e.currentTarget.style.background = "#fafafa")}
                      onMouseLeave={e => (e.currentTarget.style.background = "transparent")}
                    >
                      <td style={{ padding: "12px 20px" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                          <FileText size={14} color="#a3a3a3" />
                          <span style={{ fontSize: "13px", fontWeight: 500, color: "#0a0a0a", maxWidth: "200px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{doc.file_name ?? doc.name ?? "â€”"}</span>
                        </div>
                      </td>
                      <td style={{ padding: "12px 20px", fontSize: "13px", color: "#525252", whiteSpace: "nowrap" }}>{doc.document_type ?? doc.type ?? "â€”"}</td>
                      <td style={{ padding: "12px 20px", whiteSpace: "nowrap" }}>
                        {(doc.confidence_score ?? doc.confidence ?? 0) > 0 ? (
                          <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                            <div style={{ width: "56px", height: "5px", borderRadius: "9999px", background: "#f0f0f0" }}>
                              <div style={{ width: `${doc.confidence_score ?? doc.confidence}%`, height: "100%", borderRadius: "9999px", background: "#059669" }} />
                            </div>
                            <span style={{ fontSize: "11px", color: "#a3a3a3" }}>{doc.confidence_score ?? doc.confidence}%</span>
                          </div>
                        ) : <span style={{ fontSize: "12px", color: "#a3a3a3" }}>â€”</span>}
                      </td>
                      <td style={{ padding: "12px 20px", whiteSpace: "nowrap" }}><Badge variant={docStatusVariant[doc.status] ?? "default"}>{doc.status}</Badge></td>
                      <td style={{ padding: "12px 20px", fontSize: "13px", color: "#a3a3a3", whiteSpace: "nowrap" }}>
                        {doc.created_at ? new Date(doc.created_at).toLocaleDateString("en-AE", { day: "numeric", month: "short", year: "numeric" }) : doc.uploaded ?? "â€”"}
                      </td>
                      <td style={{ padding: "12px 24px 12px 20px", textAlign: "right", fontSize: "12px", color: "#5266eb", fontWeight: 500 }}>View â†’</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}

        {/* â”€â”€ VOUCHERS TAB â”€â”€ */}
        {tab === "vouchers" && (
          <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", overflow: "hidden" }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "14px 20px", borderBottom: "1px solid #ebebeb" }}>
              <span style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>Vouchers</span>
              <Button size="sm">+ New Voucher</Button>
            </div>

            {vouchersLoading && (
              <div style={{ padding: "40px", display: "flex", justifyContent: "center" }}>
                <Loader2 size={18} color="#5266eb" style={{ animation: "spin 1s linear infinite" }} />
                <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
              </div>
            )}

            {vouchersError && !vouchersLoading && (
              <div style={{ padding: "16px" }}>
                <ErrorBox message={vouchersError} />
              </div>
            )}

            {!vouchersLoading && !vouchersError && vouchers.length === 0 && (
              <div style={{ padding: "48px 20px", textAlign: "center" }}>
                <Receipt size={32} color="#d4d4d4" style={{ margin: "0 auto 10px" }} />
                <p style={{ fontSize: "13px", color: "#a3a3a3" }}>No vouchers for this client yet.</p>
              </div>
            )}

            {!vouchersLoading && !vouchersError && vouchers.length > 0 && (
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid #ebebeb" }}>
                    {["ID", "Description", "Amount", "Type", "Status", ""].map(h => (
                      <th key={h} style={{ padding: "10px 20px", textAlign: "left", fontSize: "11px", fontWeight: 600, color: "#a3a3a3", textTransform: "uppercase", letterSpacing: "0.05em", whiteSpace: "nowrap" }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {vouchers.map((v, i) => (
                    <tr key={v.id}
                      onClick={() => router.push(`/vouchers/${v.id}`)}
                      style={{ borderBottom: i < vouchers.length - 1 ? "1px solid #ebebeb" : "none", cursor: "pointer" }}
                      onMouseEnter={e => (e.currentTarget.style.background = "#fafafa")}
                      onMouseLeave={e => (e.currentTarget.style.background = "transparent")}
                    >
                      <td style={{ padding: "12px 20px", fontSize: "11px", fontFamily: "monospace", color: "#a3a3a3", whiteSpace: "nowrap" }}>{v.id}</td>
                      <td style={{ padding: "12px 20px", fontSize: "13px", color: "#525252", maxWidth: "240px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{v.description}</td>
                      <td style={{ padding: "12px 20px", fontSize: "13px", fontWeight: 600, color: "#0a0a0a", whiteSpace: "nowrap" }}>{v.amount}</td>
                      <td style={{ padding: "12px 20px", whiteSpace: "nowrap" }}>
                        <Badge variant={v.type === "Income" ? "accent" : "default"}>{v.type}</Badge>
                      </td>
                      <td style={{ padding: "12px 20px", whiteSpace: "nowrap" }}>
                        <Badge variant={voucherStatusVariant[v.status]}>{v.status}</Badge>
                      </td>
                      <td style={{ padding: "12px 24px 12px 20px", textAlign: "right" }}>
                        {v.status === "pending"
                          ? <Button size="sm" onClick={e => { e.stopPropagation(); handleApprove(v.id); }}>Approve</Button>
                          : <span style={{ fontSize: "12px", color: "#5266eb", fontWeight: 500 }}>View â†’</span>
                        }
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}
        {/* â”€â”€ TALLY TAB â”€â”€ */}
        {tab === "tally" && (
          <div style={{ maxWidth: "560px", display: "flex", flexDirection: "column", gap: "16px" }}>

            {/* Status banner */}
            <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", padding: "16px 20px", display: "flex", alignItems: "center", gap: "12px" }}>
              <div style={{ width: "36px", height: "36px", borderRadius: "9px", background: client?.tally_connected ? "#d1fae5" : "#f5f5f5", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                {client?.tally_connected
                  ? <Wifi size={16} color="#059669" />
                  : <WifiOff size={16} color="#a3a3a3" />}
              </div>
              <div>
                <p style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a", margin: 0 }}>
                  {client?.tally_connected ? `Connected â€” ${client.tally_company}` : "Not connected to Tally"}
                </p>
                <p style={{ fontSize: "12px", color: "#a3a3a3", margin: "2px 0 0" }}>
                  {client?.tally_connected
                    ? `${client.tally_host || "localhost"}:${client.tally_port || 9000}`
                    : "Map this client to a Tally company to enable voucher posting."}
                </p>
              </div>
              {client?.tally_last_sync && (
                <span style={{ marginLeft: "auto", fontSize: "11px", color: "#a3a3a3" }}>
                  Last sync: {new Date(client.tally_last_sync).toLocaleDateString("en-AE")}
                </span>
              )}
            </div>

            {/* Connector Credentials */}
            <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", overflow: "hidden" }}>
              <div style={{ padding: "12px 20px", borderBottom: "1px solid #ebebeb", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                <span style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>Connector Credentials</span>
                <a href={`/settings/tally?clientId=${id}`}
                  style={{ fontSize: "12px", color: "#5266eb", fontWeight: 500, textDecoration: "none" }}
                  onMouseEnter={e => (e.currentTarget.style.textDecoration = "underline")}
                  onMouseLeave={e => (e.currentTarget.style.textDecoration = "none")}
                >
                  Manage â†’
                </a>
              </div>
              <div style={{ padding: "14px 20px", display: "flex", flexDirection: "column", gap: "10px" }}>
                <p style={{ fontSize: "12px", color: "#737373", margin: 0 }}>
                  Use these credentials when running <strong>ClearbookConnector.exe</strong> on the Tally machine.
                </p>
                <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                  <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252" }}>Client ID</label>
                  <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                    <div style={{ flex: 1, height: "32px", padding: "0 10px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "12px", background: "#f5f5f5", fontFamily: "monospace", display: "flex", alignItems: "center", overflow: "hidden", whiteSpace: "nowrap" as const }}>
                      {id}
                    </div>
                    <button onClick={() => navigator.clipboard.writeText(id)}
                      style={{ flexShrink: 0, width: "32px", height: "32px", borderRadius: "7px", border: "1px solid #e0e0e0", background: "#fff", cursor: "pointer", display: "flex", alignItems: "center", justifyContent: "center", color: "#737373" }}
                      title="Copy Client ID">
                      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
                    </button>
                  </div>
                </div>
                <p style={{ fontSize: "11.5px", color: "#a3a3a3", margin: 0 }}>
                  Click <strong>Manage â†’</strong> above to generate or view the API Key.
                </p>
              </div>
            </div>

            {/* Config form */}
            <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", overflow: "hidden" }}>
              <div style={{ padding: "12px 20px", borderBottom: "1px solid #ebebeb" }}>
                <span style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>Tally Connection</span>
              </div>
              <div style={{ padding: "20px", display: "flex", flexDirection: "column", gap: "14px" }}>

                <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
                  <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252" }}>
                    Tally Company Name <span style={{ color: "#dc2626" }}>*</span>
                  </label>
                  <input value={tallyCompany} onChange={e => setTallyCompany(e.target.value)}
                    placeholder="e.g. ABC Trading LLC"
                    style={{ height: "34px", padding: "0 10px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "13px", color: "#0a0a0a", background: "#fff", outline: "none", fontFamily: "var(--font-family-sans)" }}
                    onFocus={e => (e.target.style.borderColor = "#5266eb")}
                    onBlur={e => (e.target.style.borderColor = "#e0e0e0")}
                  />
                  <p style={{ fontSize: "11px", color: "#a3a3a3", margin: 0 }}>Must match the company name exactly as it appears in Tally</p>
                </div>

                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "12px" }}>
                  <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
                    <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252" }}>Host</label>
                    <input value={tallyHost} onChange={e => setTallyHost(e.target.value)} placeholder="localhost"
                      style={{ height: "34px", padding: "0 10px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "13px", color: "#0a0a0a", background: "#fff", outline: "none", fontFamily: "var(--font-family-sans)" }}
                      onFocus={e => (e.target.style.borderColor = "#5266eb")}
                      onBlur={e => (e.target.style.borderColor = "#e0e0e0")}
                    />
                  </div>
                  <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
                    <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252" }}>Port</label>
                    <input type="number" value={tallyPort} onChange={e => setTallyPort(e.target.value)} placeholder="9000"
                      style={{ height: "34px", padding: "0 10px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "13px", fontFamily: "monospace", color: "#0a0a0a", background: "#fff", outline: "none" }}
                      onFocus={e => (e.target.style.borderColor = "#5266eb")}
                      onBlur={e => (e.target.style.borderColor = "#e0e0e0")}
                    />
                  </div>
                </div>

                <label style={{ display: "flex", alignItems: "center", gap: "8px", cursor: "pointer" }}>
                  <input type="checkbox" checked={tallyEduMode} onChange={e => setTallyEduMode(e.target.checked)} style={{ width: "14px", height: "14px", cursor: "pointer" }} />
                  <span style={{ fontSize: "12.5px", color: "#525252" }}>EDU mode (posts vouchers on last day of previous month)</span>
                </label>

                {tallyError && (
                  <p style={{ fontSize: "12px", color: "#dc2626", background: "#fef2f2", border: "1px solid #fca5a5", padding: "8px 12px", borderRadius: "7px", display: "flex", alignItems: "center", gap: "6px" }}>
                    <AlertCircle size={12} /> {tallyError}
                  </p>
                )}

                {tallyTestResult && (
                  <div style={{ display: "flex", alignItems: "flex-start", gap: "8px", padding: "10px 14px", background: tallyTestResult.ok ? "#d1fae5" : "#fef2f2", border: `1px solid ${tallyTestResult.ok ? "#6ee7b7" : "#fca5a5"}`, borderRadius: "8px" }}>
                    {tallyTestResult.ok ? <CheckCircle size={13} color="#059669" style={{ flexShrink: 0 }} /> : <AlertCircle size={13} color="#dc2626" style={{ flexShrink: 0 }} />}
                    <span style={{ fontSize: "12px", color: tallyTestResult.ok ? "#059669" : "#dc2626" }}>{tallyTestResult.message}</span>
                  </div>
                )}
              </div>

              <div style={{ display: "flex", justifyContent: "space-between", padding: "12px 20px", borderTop: "1px solid #ebebeb" }}>
                <button onClick={handleTestTally} disabled={tallyTesting}
                  style={{ height: "32px", padding: "0 14px", background: "none", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "12.5px", color: "#525252", cursor: tallyTesting ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
                  onMouseEnter={e => { if (!tallyTesting) e.currentTarget.style.background = "#f5f5f5"; }}
                  onMouseLeave={e => { if (!tallyTesting) e.currentTarget.style.background = "none"; }}
                >
                  {tallyTesting && <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} />}
                  {tallyTesting ? "Testingâ€¦" : "Test Connection"}
                </button>
                <button type="button" onClick={handlePushMasters} disabled={mastersPushing}
                  style={{ height: "32px", padding: "0 14px", background: "none", border: "1px solid #5266eb", borderRadius: "7px", fontSize: "12.5px", color: "#5266eb", cursor: mastersPushing ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
                >
                  {mastersPushing ? "Syncing..." : "Sync Masters"}
                </button>
                {mastersResult && (
                  <span style={{ fontSize: "12px", color: mastersResult.ok ? "#16a34a" : "#dc2626" }}>
                    {mastersResult.message}
                  </span>
                )}
                <button onClick={handleSaveTally} disabled={tallySaving}
                  style={{ height: "32px", padding: "0 16px", background: tallySaving ? "#a5b0f5" : "#5266eb", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: tallySaving ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
                  onMouseEnter={e => { if (!tallySaving) e.currentTarget.style.background = "#4254d4"; }}
                  onMouseLeave={e => { if (!tallySaving) e.currentTarget.style.background = "#5266eb"; }}
                >
                  {tallySaving && <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} />}
                  {tallySaved && <CheckCircle size={12} />}
                  {tallySaving ? "Savingâ€¦" : tallySaved ? "Saved!" : "Save Mapping"}
                </button>
              </div>
            </div>



            {/* Opening balances: posted once to Tally */}
            <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "12px", overflow: "hidden" }}>
              <div style={{ padding: "12px 20px", borderBottom: "1px solid #ebebeb" }}>
                <p style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a", margin: 0 }}>Opening balances</p>
                <p style={{ fontSize: "12px", color: "#a3a3a3", margin: "2px 0 0" }}>
                  The books-beginning journal, posted to Tally once for this company.
                </p>
              </div>
              <div style={{ padding: "16px 20px", display: "flex", flexDirection: "column", gap: "12px" }}>
                {client?.opening_balances_posted_at ? (
                  <p style={{ fontSize: "12.5px", color: "#16a34a", margin: 0 }}>
                    Posted on {new Date(client.opening_balances_posted_at).toLocaleDateString("en-AE")}. Opening balances are not posted twice.
                  </p>
                ) : !client?.tally_connected ? (
                  <p style={{ fontSize: "12.5px", color: "#a3a3a3", margin: 0 }}>
                    Save the Tally mapping above before entering opening balances.
                  </p>
                ) : (
                  <>
                    <label style={{ display: "flex", flexDirection: "column", gap: "4px", fontSize: "12px", color: "#525252", maxWidth: "220px" }}>
                      Books beginning from
                      <input type="date" value={openingBooksBegin} onChange={e => setOpeningBooksBegin(e.target.value)}
                        style={{ height: "32px", border: "1px solid #d4d4d4", borderRadius: "7px", padding: "0 8px", fontSize: "12.5px" }} />
                    </label>

                    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                      {openingRows.map((r, i) => (
                        <div key={i} style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) 150px 64px 100px 24px", gap: "6px", alignItems: "center" }}>
                          <input placeholder="Ledger name" value={r.ledger}
                            onChange={e => setOpeningRows(rows => rows.map((x, j) => j === i ? { ...x, ledger: e.target.value } : x))}
                            style={{ height: "32px", border: "1px solid #d4d4d4", borderRadius: "7px", padding: "0 8px", fontSize: "12.5px" }} />
                          <select value={r.group}
                            onChange={e => setOpeningRows(rows => rows.map((x, j) => j === i ? { ...x, group: e.target.value } : x))}
                            style={{ height: "32px", border: "1px solid #d4d4d4", borderRadius: "7px", padding: "0 6px", fontSize: "12.5px" }}>
                            {OPENING_GROUPS.map(g => <option key={g} value={g}>{g}</option>)}
                          </select>
                          <select value={r.type}
                            onChange={e => setOpeningRows(rows => rows.map((x, j) => j === i ? { ...x, type: e.target.value as "debit" | "credit" } : x))}
                            style={{ height: "32px", border: "1px solid #d4d4d4", borderRadius: "7px", padding: "0 6px", fontSize: "12.5px" }}>
                            <option value="debit">Dr</option>
                            <option value="credit">Cr</option>
                          </select>
                          <input type="number" min="0" step="0.01" placeholder="0.00" value={r.amount}
                            onChange={e => setOpeningRows(rows => rows.map((x, j) => j === i ? { ...x, amount: e.target.value } : x))}
                            style={{ height: "32px", border: "1px solid #d4d4d4", borderRadius: "7px", padding: "0 8px", fontSize: "12.5px", textAlign: "right" }} />
                          <button type="button" aria-label="Remove line"
                            onClick={() => setOpeningRows(rows => rows.filter((_, j) => j !== i))}
                            style={{ background: "none", border: "none", cursor: "pointer", color: "#a3a3a3", padding: 0 }}>
                            <Trash2 size={14} />
                          </button>
                        </div>
                      ))}
                    </div>

                    {(() => {
                      const dr = openingRows.filter(r => r.type === "debit").reduce((s, r) => s + (parseFloat(r.amount) || 0), 0);
                      const cr = openingRows.filter(r => r.type === "credit").reduce((s, r) => s + (parseFloat(r.amount) || 0), 0);
                      const balanced = Math.abs(dr - cr) < 0.005;
                      return (
                        <p style={{ fontSize: "12px", color: balanced ? "#16a34a" : "#dc2626", margin: 0 }}>
                          Debits {dr.toFixed(2)} Â· Credits {cr.toFixed(2)}{balanced ? " Â· balanced" : ` Â· difference ${(dr - cr).toFixed(2)}`}
                        </p>
                      );
                    })()}

                    {openingError && <p style={{ fontSize: "12px", color: "#dc2626", margin: 0 }}>{openingError}</p>}
                    {openingResult && <p style={{ fontSize: "12px", color: "#16a34a", margin: 0 }}>{openingResult}</p>}

                    <div style={{ display: "flex", gap: "8px" }}>
                      <button type="button"
                        onClick={() => setOpeningRows(rows => [...rows, { ledger: "", group: "Sundry Debtors", type: "debit", amount: "" }])}
                        style={{ height: "32px", padding: "0 12px", background: "none", border: "1px solid #d4d4d4", borderRadius: "7px", fontSize: "12.5px", color: "#525252", cursor: "pointer", display: "flex", alignItems: "center", gap: "6px" }}>
                        <Plus size={12} /> Add line
                      </button>
                      <button type="button" onClick={handleOpeningPost} disabled={openingPosting}
                        style={{ height: "32px", padding: "0 16px", background: openingPosting ? "#a5b0f5" : "#5266eb", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: openingPosting ? "not-allowed" : "pointer", display: "flex", alignItems: "center", gap: "6px" }}>
                        {openingPosting && <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} />}
                        {openingPosting ? "Postingâ€¦" : "Post opening balances"}
                      </button>
                    </div>
                  </>
                )}
              </div>
            </div>
          </div>
        )}

        {/* â”€â”€ PERIODS TAB â”€â”€ */}
        {tab === "periods" && (
          <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>

            {/* Header row */}
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <span style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>Accounting Periods</span>
              <button onClick={() => setShowNewPeriod(v => !v)}
                style={{ display: "flex", alignItems: "center", gap: "5px", height: "30px", padding: "0 12px", background: "#5266eb", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
                onMouseEnter={e => e.currentTarget.style.background = "#4254d4"}
                onMouseLeave={e => e.currentTarget.style.background = "#5266eb"}
              >
                <Plus size={12} /> New Period
              </button>
            </div>

            {/* New period form */}
            {showNewPeriod && (
              <div style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "10px", padding: "16px", display: "flex", flexDirection: "column", gap: "12px" }}>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px" }}>
                  <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                    <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252" }}>Period Start</label>
                    <input type="date" value={newPeriodStart} onChange={e => setNewPeriodStart(e.target.value)}
                      style={{ height: "32px", padding: "0 10px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "13px", fontFamily: "var(--font-family-sans)" }} />
                  </div>
                  <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                    <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252" }}>Period End</label>
                    <input type="date" value={newPeriodEnd} onChange={e => setNewPeriodEnd(e.target.value)}
                      style={{ height: "32px", padding: "0 10px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "13px", fontFamily: "var(--font-family-sans)" }} />
                  </div>
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                  <label style={{ fontSize: "11.5px", fontWeight: 600, color: "#525252" }}>Label (optional)</label>
                  <input value={newPeriodLabel} onChange={e => setNewPeriodLabel(e.target.value)} placeholder="e.g. October 2026"
                    style={{ height: "32px", padding: "0 10px", borderRadius: "7px", border: "1px solid #e0e0e0", fontSize: "13px", fontFamily: "var(--font-family-sans)" }} />
                </div>
                <label style={{ display: "flex", alignItems: "center", gap: "8px", cursor: "pointer" }}>
                  <input type="checkbox" checked={newPeriodVat} onChange={e => setNewPeriodVat(e.target.checked)} style={{ width: "14px", height: "14px" }} />
                  <span style={{ fontSize: "12.5px", color: "#525252" }}>VAT period (includes filing steps 22â€“25)</span>
                </label>
                <div style={{ display: "flex", gap: "8px", justifyContent: "flex-end" }}>
                  <button onClick={() => setShowNewPeriod(false)}
                    style={{ height: "30px", padding: "0 14px", background: "none", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "12.5px", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}>
                    Cancel
                  </button>
                  <button onClick={handleCreatePeriod} disabled={newPeriodSaving || !newPeriodStart || !newPeriodEnd}
                    style={{ height: "30px", padding: "0 14px", background: "#5266eb", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", fontFamily: "var(--font-family-sans)", opacity: (!newPeriodStart || !newPeriodEnd) ? 0.5 : 1 }}>
                    {newPeriodSaving ? "Creatingâ€¦" : "Create Period"}
                  </button>
                </div>
              </div>
            )}

            {/* Periods list */}
            {periodsLoading && (
              <div style={{ display: "flex", justifyContent: "center", padding: "32px" }}>
                <Loader2 size={18} color="#5266eb" style={{ animation: "spin 1s linear infinite" }} />
              </div>
            )}

            {!periodsLoading && periods.length === 0 && (
              <div style={{ textAlign: "center", padding: "40px", color: "#a3a3a3", fontSize: "13px" }}>
                No periods yet. Click <strong>New Period</strong> to open the first month.
              </div>
            )}

            {!periodsLoading && periods.map(period => {
              const total = period.checklist.length;
              const done = period.checklist.filter(i => i.status === "COMPLETE").length;
              const pct = total ? Math.round((done / total) * 100) : 0;
              const isOpen = expandedPeriod === period.id;
              const statusColor: Record<string, string> = { OPEN: "#f59e0b", CLOSED: "#059669", FILED: "#5266eb" };
              const statusBg: Record<string, string> = { OPEN: "#fffbeb", CLOSED: "#d1fae5", FILED: "#eef0fd" };
              const phases = ["OPEN_MONTH", "TRANSACTION_ENTRY", "RECONCILIATION", "MONTH_END_ADJUSTMENTS", "CLOSE_AND_VERIFY", "FILING"];
              const phaseLabels: Record<string, string> = {
                OPEN_MONTH: "Phase 1 â€” Open Month",
                TRANSACTION_ENTRY: "Phase 2 â€” Transaction Entry",
                RECONCILIATION: "Phase 3 â€” Reconciliation",
                MONTH_END_ADJUSTMENTS: "Phase 4 â€” Month-End Adjustments",
                CLOSE_AND_VERIFY: "Phase 5 â€” Close & Verify",
                FILING: "Phase 6 â€” Filing",
              };
              return (
                <div key={period.id} style={{ background: "#ffffff", border: "1px solid #ebebeb", borderRadius: "10px", overflow: "hidden" }}>
                  {/* Period header row */}
                  <div onClick={() => setExpandedPeriod(isOpen ? null : period.id)}
                    style={{ display: "flex", alignItems: "center", gap: "12px", padding: "12px 16px", cursor: "pointer" }}
                    onMouseEnter={e => e.currentTarget.style.background = "#fafafa"}
                    onMouseLeave={e => e.currentTarget.style.background = "#ffffff"}
                  >
                    {isOpen ? <ChevronDown size={14} color="#737373" /> : <ChevronRight size={14} color="#737373" />}
                    <div style={{ flex: 1 }}>
                      <div style={{ fontSize: "13px", fontWeight: 600, color: "#0a0a0a" }}>
                        {period.label || `${period.period_start} â†’ ${period.period_end}`}
                      </div>
                      <div style={{ fontSize: "11.5px", color: "#a3a3a3", marginTop: "1px" }}>
                        {period.period_start} â€“ {period.period_end}
                        {period.is_vat_period && <span style={{ marginLeft: "8px", color: "#5266eb", fontWeight: 600 }}>VAT</span>}
                      </div>
                    </div>
                    {/* Progress bar */}
                    <div style={{ width: "80px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "3px" }}>
                        <span style={{ fontSize: "10.5px", color: "#a3a3a3" }}>{done}/{total}</span>
                        <span style={{ fontSize: "10.5px", color: "#a3a3a3" }}>{pct}%</span>
                      </div>
                      <div style={{ height: "4px", background: "#f0f0f0", borderRadius: "2px" }}>
                        <div style={{ width: `${pct}%`, height: "100%", background: "#5266eb", borderRadius: "2px", transition: "width 0.3s" }} />
                      </div>
                    </div>
                    {/* Status badge */}
                    <span style={{ fontSize: "11px", fontWeight: 600, padding: "3px 8px", borderRadius: "5px", background: statusBg[period.status] ?? "#f5f5f5", color: statusColor[period.status] ?? "#737373" }}>
                      {period.status}
                    </span>
                  </div>

                  {/* Expanded checklist */}
                  {isOpen && (
                    <div style={{ borderTop: "1px solid #ebebeb" }}>
                      {phases.map(phase => {
                        const items = period.checklist.filter(i => i.phase === phase);
                        if (items.length === 0) return null;
                        return (
                          <div key={phase}>
                            <div style={{ padding: "8px 16px 4px", fontSize: "11px", fontWeight: 700, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.06em", background: "#fafafa", borderBottom: "1px solid #f0f0f0" }}>
                              {phaseLabels[phase]}
                            </div>
                            {items.map(item => {
                              const isNA = (item.status as string) === "NOT_APPLICABLE";
                              const isDone = (item.status as string) === "COMPLETE";
                              return (
                                <div key={item.id} style={{ display: "flex", alignItems: "flex-start", gap: "10px", padding: "9px 16px", borderBottom: "1px solid #f5f5f5", opacity: isNA ? 0.45 : 1 }}>
                                  <input type="checkbox" checked={isDone} disabled={isNA}
                                    onChange={() => !isNA && handleTickItem(period.id, item.item_key, item.status)}
                                    style={{ marginTop: "1px", width: "14px", height: "14px", cursor: isNA ? "default" : "pointer", flexShrink: 0 }}
                                  />
                                  <div style={{ flex: 1 }}>
                                    <div style={{ fontSize: "12.5px", color: isDone ? "#a3a3a3" : "#0a0a0a", textDecoration: isDone ? "line-through" : "none", fontWeight: 500 }}>
                                      {item.step_number}. {item.title}
                                    </div>
                                    {item.description && (
                                      <div style={{ fontSize: "11px", color: "#a3a3a3", marginTop: "2px" }}>{item.description}</div>
                                    )}
                                  </div>
                                  {isDone && item.completed_at && (
                                    <span style={{ fontSize: "10.5px", color: "#a3a3a3", flexShrink: 0 }}>
                                      {new Date(item.completed_at).toLocaleDateString("en-AE")}
                                    </span>
                                  )}
                                  {isNA && <span style={{ fontSize: "10.5px", color: "#a3a3a3", flexShrink: 0 }}>N/A</span>}
                                </div>
                              );
                            })}
                          </div>
                        );
                      })}
                {/* VAT Return Form */}
                {period.is_vat_period && vatReturns[period.id] && (() => {
                  const vr = vatReturns[period.id];
                  const b = vr.boxes;
                  const aed = (n: number) => "AED " + n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
                  const inpStyle = { height: "30px", padding: "0 8px", border: "1px solid #e0e0e0", borderRadius: "6px", fontSize: "12px", width: "130px", textAlign: "right" as const, fontFamily: "var(--font-family-sans)" };
                  const rowSt = { display: "flex", alignItems: "center", justifyContent: "space-between", padding: "7px 16px", borderBottom: "1px solid #f5f5f5", fontSize: "12.5px" };
                  const lbl = { color: "#525252", flex: 1 };
                  const autoVal = { fontSize: "12.5px", fontWeight: 600, color: "#0a0a0a", width: "130px", textAlign: "right" as const };
                  const secHdr = { padding: "7px 16px 4px", fontSize: "11px", fontWeight: 700, color: "#a3a3a3", textTransform: "uppercase" as const, letterSpacing: "0.06em", background: "#fafafa", borderBottom: "1px solid #f0f0f0", display: "flex", justifyContent: "space-between" };
                  return (
                    <div style={{ borderTop: "2px solid #5266eb" }}>
                      <div style={{ padding: "10px 16px 6px", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                        <span style={{ fontSize: "12px", fontWeight: 700, color: "#5266eb" }}>UAE VAT Return (VAT 201)</span>
                        <span style={{ fontSize: "11px", padding: "2px 8px", borderRadius: "4px", background: vr.status === "APPROVED" ? "#f0fdf4" : "#fef9c3", color: vr.status === "APPROVED" ? "#059669" : "#b45309", fontWeight: 600 }}>{vr.status}</span>
                      </div>
                      <div style={secHdr}><span>A â€” Sales &amp; All Other Outputs</span><span style={{ color: "#737373", fontWeight: 400 }}>Amount (AED) | VAT (AED)</span></div>
                      <div style={rowSt}><span style={lbl}>Box 1 â€” Standard rated supplies (5%)</span>
                        <div style={{ display: "flex", gap: "6px" }}>
                          <input type="number" style={inpStyle} placeholder="Amount" value={b.box1.amount || ""} onChange={e => handleUpdateVat(period.id, "box1_amount", parseFloat(e.target.value)||0)} />
                          <input type="number" style={inpStyle} placeholder="VAT" value={b.box1.vat || ""} onChange={e => handleUpdateVat(period.id, "box1_vat", parseFloat(e.target.value)||0)} />
                        </div>
                      </div>
                      <div style={rowSt}><span style={lbl}>Box 2 â€” Exempt supplies</span>
                        <input type="number" style={inpStyle} placeholder="Amount" value={b.box2.amount || ""} onChange={e => handleUpdateVat(period.id, "box2_amount", parseFloat(e.target.value)||0)} />
                      </div>
                      <div style={rowSt}><span style={lbl}>Box 3 â€” Zero-rated supplies</span>
                        <input type="number" style={inpStyle} placeholder="Amount" value={b.box3.amount || ""} onChange={e => handleUpdateVat(period.id, "box3_amount", parseFloat(e.target.value)||0)} />
                      </div>
                      <div style={{ ...rowSt, background: "#fafafa" }}><span style={{ ...lbl, fontWeight: 600 }}>Box 4 â€” Total sales (auto)</span><span style={autoVal}>{aed(b.box4.amount)}</span></div>
                      <div style={rowSt}><span style={lbl}>Box 5 â€” Reverse charge supplies</span>
                        <input type="number" style={inpStyle} placeholder="Amount" value={b.box5.amount || ""} onChange={e => handleUpdateVat(period.id, "box5_amount", parseFloat(e.target.value)||0)} />
                      </div>
                      <div style={{ ...rowSt, background: "#eff6ff" }}><span style={{ ...lbl, fontWeight: 700, color: "#1d4ed8" }}>Box 8 â€” Total Output VAT</span><span style={{ ...autoVal, color: "#1d4ed8", fontSize: "14px" }}>{aed(b.box8_total_output_vat)}</span></div>
                      <div style={secHdr}><span>B â€” Purchases &amp; All Other Inputs</span><span style={{ color: "#737373", fontWeight: 400 }}>Amount (AED) | VAT (AED)</span></div>
                      <div style={rowSt}><span style={lbl}>Box 6 â€” Standard rated expenses (5%)</span>
                        <div style={{ display: "flex", gap: "6px" }}>
                          <input type="number" style={inpStyle} placeholder="Amount" value={b.box6.amount || ""} onChange={e => handleUpdateVat(period.id, "box6_amount", parseFloat(e.target.value)||0)} />
                          <input type="number" style={inpStyle} placeholder="VAT" value={b.box6.vat || ""} onChange={e => handleUpdateVat(period.id, "box6_vat", parseFloat(e.target.value)||0)} />
                        </div>
                      </div>
                      <div style={rowSt}><span style={lbl}>Box 7 â€” Exempt purchases</span>
                        <input type="number" style={inpStyle} placeholder="Amount" value={b.box7.amount || ""} onChange={e => handleUpdateVat(period.id, "box7_amount", parseFloat(e.target.value)||0)} />
                      </div>
                      <div style={rowSt}><span style={lbl}>Box 9 â€” Goods imported into UAE</span>
                        <div style={{ display: "flex", gap: "6px" }}>
                          <input type="number" style={inpStyle} placeholder="Amount" value={b.box9.amount || ""} onChange={e => handleUpdateVat(period.id, "box9_amount", parseFloat(e.target.value)||0)} />
                          <input type="number" style={inpStyle} placeholder="VAT" value={b.box9.vat || ""} onChange={e => handleUpdateVat(period.id, "box9_vat", parseFloat(e.target.value)||0)} />
                        </div>
                      </div>
                      <div style={rowSt}><span style={lbl}>Box 10 â€” Adjustments (output VAT)</span>
                        <div style={{ display: "flex", gap: "6px" }}>
                          <input type="number" style={inpStyle} placeholder="Amount" value={b.box10.amount || ""} onChange={e => handleUpdateVat(period.id, "box10_amount", parseFloat(e.target.value)||0)} />
                          <input type="number" style={inpStyle} placeholder="VAT" value={b.box10.vat || ""} onChange={e => handleUpdateVat(period.id, "box10_vat", parseFloat(e.target.value)||0)} />
                        </div>
                      </div>
                      <div style={rowSt}><span style={lbl}>Box 11 â€” Adjustments (input VAT)</span>
                        <div style={{ display: "flex", gap: "6px" }}>
                          <input type="number" style={inpStyle} placeholder="Amount" value={b.box11.amount || ""} onChange={e => handleUpdateVat(period.id, "box11_amount", parseFloat(e.target.value)||0)} />
                          <input type="number" style={inpStyle} placeholder="VAT" value={b.box11.vat || ""} onChange={e => handleUpdateVat(period.id, "box11_vat", parseFloat(e.target.value)||0)} />
                        </div>
                      </div>
                      <div style={rowSt}><span style={lbl}>Box 12 â€” Output VAT due on imports</span>
                        <div style={{ display: "flex", gap: "6px" }}>
                          <input type="number" style={inpStyle} placeholder="Amount" value={b.box12.amount || ""} onChange={e => handleUpdateVat(period.id, "box12_amount", parseFloat(e.target.value)||0)} />
                          <input type="number" style={inpStyle} placeholder="VAT" value={b.box12.vat || ""} onChange={e => handleUpdateVat(period.id, "box12_vat", parseFloat(e.target.value)||0)} />
                        </div>
                      </div>
                      <div style={{ ...rowSt, background: "#eff6ff" }}><span style={{ ...lbl, fontWeight: 700, color: "#1d4ed8" }}>Box 13 â€” Total Input VAT recoverable</span><span style={{ ...autoVal, color: "#1d4ed8", fontSize: "14px" }}>{aed(b.box13_total_input_vat)}</span></div>
                      <div style={{ margin: "12px 16px", padding: "14px 20px", background: b.box14_net_vat_due > 0 ? "#fef2f2" : "#f0fdf4", borderRadius: "10px", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                        <div>
                          <div style={{ fontSize: "11px", fontWeight: 700, color: "#737373", textTransform: "uppercase" as const, letterSpacing: "0.06em" }}>Box 14 â€” Net VAT Payable to FTA</div>
                          <div style={{ fontSize: "10.5px", color: "#a3a3a3", marginTop: "2px" }}>Box 8 âˆ’ Box 13</div>
                        </div>
                        <div style={{ fontSize: "22px", fontWeight: 800, color: b.box14_net_vat_due > 0 ? "#dc2626" : "#059669" }}>{aed(b.box14_net_vat_due)}</div>
                      </div>
                      {vatSaving && <div style={{ padding: "4px 16px 8px", fontSize: "11px", color: "#a3a3a3" }}>Savingâ€¦</div>}
                    </div>
                  );
                })()}
                    </div>
                  )}
                </div>
              );
            })}

          </div>
        )}

      </div>

      {/* â”€â”€ DELETE CONFIRM DIALOG â”€â”€ */}
      {showDeleteConfirm && client && (
        <div
          onClick={() => { if (!deleting) setShowDeleteConfirm(false); }}
          style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.35)", backdropFilter: "blur(4px)", zIndex: 200, display: "flex", alignItems: "center", justifyContent: "center", padding: "20px" }}
        >
          <div
            onClick={e => e.stopPropagation()}
            style={{ background: "#ffffff", borderRadius: "12px", boxShadow: "0 20px 60px rgba(0,0,0,0.15)", width: "100%", maxWidth: "420px", padding: "24px" }}
          >
            <div style={{ display: "flex", alignItems: "flex-start", gap: "14px", marginBottom: "20px" }}>
              <div style={{ width: "38px", height: "38px", borderRadius: "10px", background: "#fef2f2", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
                <Trash2 size={16} color="#dc2626" />
              </div>
              <div>
                <h3 style={{ fontSize: "14px", fontWeight: 650, color: "#0a0a0a", marginBottom: "4px" }}>Delete Company</h3>
                <p style={{ fontSize: "13px", color: "#525252", lineHeight: 1.5 }}>
                  This will permanently delete <strong>{client.name}</strong> and all its documents and vouchers. This cannot be undone.
                </p>
              </div>
            </div>
            <div style={{ display: "flex", gap: "8px", justifyContent: "flex-end" }}>
              <button
                onClick={() => setShowDeleteConfirm(false)}
                disabled={deleting}
                style={{ height: "32px", padding: "0 14px", background: "none", border: "1px solid #ebebeb", borderRadius: "7px", fontSize: "13px", color: "#525252", cursor: "pointer", fontFamily: "var(--font-family-sans)" }}
              >Cancel</button>
              <button
                onClick={handleDeleteClient}
                disabled={deleting}
                style={{ height: "32px", padding: "0 14px", background: deleting ? "#f5f5f5" : "#dc2626", color: deleting ? "#a3a3a3" : "#fff", border: "none", borderRadius: "7px", fontSize: "13px", fontWeight: 600, cursor: deleting ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
              >
                {deleting ? <><Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} /> Deletingâ€¦</> : "Delete Company"}
              </button>
            </div>
          </div>
        </div>
      )}

      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}

export default function ClientDetailPage() {
  return (
    <Suspense fallback={
      <div style={{ minHeight: "100vh", background: "#fafafa", display: "flex", alignItems: "center", justifyContent: "center" }}>
        <Loader2 size={20} color="#5266eb" style={{ animation: "spin 1s linear infinite" }} />
        <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
      </div>
    }>
      <ClientDetailInner />
    </Suspense>
  );
}