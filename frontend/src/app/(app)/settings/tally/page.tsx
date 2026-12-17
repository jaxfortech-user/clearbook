"use client";
import { CompanyTallySetup } from "@/components/company-tally-setup";

import { useEffect, useState, Suspense } from "react";
import { useSearchParams, useRouter } from "next/navigation";
import { Topbar, WorkspaceLoading } from "@/components/layout/topbar";
import { AlertCircle, CheckCircle, Loader2, Plug, Copy, Check, Database, Monitor } from "lucide-react";
import Link from "next/link";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

const inputStyle = {
  height: "36px", padding: "0 11px", borderRadius: "7px",
  border: "1px solid #e0e0e0", fontSize: "13px", color: "#192952",
  background: "#ffffff", outline: "none", width: "100%",
  fontFamily: "var(--font-family-sans)", boxSizing: "border-box" as const,
};

function Field({ label, hint, required, children }: { label: string; hint?: string; required?: boolean; children: React.ReactNode }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
      <label style={{ fontSize: "12px", fontWeight: 600, color: "#525252", letterSpacing: "0.01em" }}>
        {label}{required && <span style={{ color: "#dc2626", marginLeft: "2px" }}>*</span>}
      </label>
      {children}
      {hint && <p style={{ fontSize: "11.5px", color: "#5a6b89", margin: 0 }}>{hint}</p>}
    </div>
  );
}

function CopyField({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  const [copied, setCopied] = useState(false);
  function handleCopy() {
    navigator.clipboard.writeText(value).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
      <label style={{ fontSize: "12px", fontWeight: 600, color: "#525252", letterSpacing: "0.01em" }}>{label}</label>
      <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", gap: "8px" }}>
        <div style={{
          flex: 1, height: "36px", padding: "0 11px", borderRadius: "7px",
          border: "1px solid #e0e0e0", fontSize: "12.5px", color: "#192952",
          background: "#f5f5f5", fontFamily: mono ? "monospace" : "var(--font-family-sans)",
          display: "flex", alignItems: "center", overflow: "hidden",
          whiteSpace: "nowrap" as const, textOverflow: "ellipsis",
        }}>
          {value || <span style={{ color: "#5a6b89" }}>—</span>}
        </div>
        <button
          onClick={handleCopy}
          disabled={!value}
          title="Copy to clipboard"
          style={{
            flexShrink: 0, width: "36px", height: "36px", display: "flex", alignItems: "center",
            justifyContent: "center", borderRadius: "7px", border: "1px solid #e0e0e0",
            background: copied ? "#d1fae5" : "#ffffff", cursor: value ? "pointer" : "not-allowed",
            color: copied ? "#059669" : "#737373", transition: "all 0.15s",
          }}
        >
          {copied ? <Check size={14} /> : <Copy size={14} />}
        </button>
      </div>
    </div>
  );
}

const STATUS_STYLE: Record<string, { color: string; label: string }> = {
  connected:     { color: "#059669", label: "Tally PC online" },
  checking: { color: "#2f52c4", label: "Checking Tally" },
  no_company: { color: "#925900", label: "Open a company in Tally" },
  tally_unresponsive: { color: "#b42318", label: "Tally is not responding · checking again automatically" },
  tally_offline: { color: "#f59e0b", label: "Tally PC running, Tally closed" },
  offline:       { color: "#f59e0b", label: "Tally PC offline" },
  not_installed: { color: "#5a6b89", label: "No Tally PC assigned" },
};

type ConnectorOption = { id: string; name: string; status: string };

function TallySettingsInner() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const clientId = searchParams.get("clientId");

  // Redirect to clients list if no client selected
  useEffect(() => {
    if (!clientId) router.replace("/clients");
  }, [clientId, router]);

  const [mounted, setMounted] = useState(false);
  const [loading, setLoading] = useState(false);
  const [host, setHost] = useState("localhost");
  const [port, setPort] = useState("9000");
  const [company, setCompany] = useState("");
  const [connectorStatus, setConnectorStatus] = useState("not_installed");
  const [connectorId, setConnectorId] = useState("");
  const [connectors, setConnectors] = useState<ConnectorOption[]>([]);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [testError, setTestError] = useState("");
  const [pushingLedgers, setPushingLedgers] = useState(false);
  const [pushResult, setPushResult] = useState<{ ok: boolean; message: string; detail?: string } | null>(null);

  function getToken() {
    return typeof window !== "undefined" ? localStorage.getItem("clearbook_token") : null;
  }
  function authHeader() {
    const t = getToken();
    return t ? { Authorization: `Bearer ${t}` } as HeadersInit : undefined;
  }

  useEffect(() => {
    async function load() {
      if (clientId) {
        setLoading(true);
        try {
          const res = await fetch(`${API}/api/v1/tally/settings/${clientId}`, {
            headers: { ...authHeader() },
          });
          if (res.ok) {
            const cfg = await res.json();
            if (cfg.tally_host)             setHost(cfg.tally_host);
            if (cfg.tally_port)             setPort(String(cfg.tally_port));
            if (cfg.tally_company)          setCompany(cfg.tally_company);
            if (cfg.tally_connector_status) setConnectorStatus(cfg.tally_connector_status);
            setConnectorId(cfg.connector_id || "");
          }
          const cRes = await fetch(`${API}/api/v1/connector/connectors`, { headers: { ...authHeader() } });
          if (cRes.ok) {
            const data = await cRes.json();
            setConnectors(data.connectors.map((c: any) => ({ id: c.id, name: c.name, status: c.status })));
          }
        } catch {}
        setLoading(false);
      }
      setMounted(true);
    }
    load();
  }, [clientId]); // eslint-disable-line react-hooks/exhaustive-deps

  async function handleSave() {
    if (!clientId) { setTestError("Open Tally settings from the company you want to configure."); return; }
    if (!company.trim()) return;
    setSaving(true);
    if (clientId) {
      try {
        const response = await fetch(`${API}/api/v1/tally/settings/${clientId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json", ...authHeader() },
          body: JSON.stringify({
            tally_host:    host.trim() || "localhost",
            tally_port:    parseInt(port) || 9000,
            tally_company: company.trim(),
            connector_id:  connectorId,
          }),
        });
        if (!response.ok) {
          const result = await response.json();
          throw new Error(typeof result.detail === "string" ? result.detail : "Could not save company settings");
        }
      } catch (error) {
        setTestError(error instanceof Error ? error.message : "Could not save company settings");
        setSaving(false);
        return;
      }
    }
    setSaving(false);
    window.dispatchEvent(new CustomEvent("clearbook:tally-settings-saved", { detail: { clientId } }));
    setSaved(true);
    setTimeout(() => setSaved(false), 3000);
  }

  async function handleTest() {
    setTestError("");
    if (!company.trim()) {
      setTestError("Please enter the Tally company name before testing.");
      return;
    }
    setTesting(true);
    setTestResult(null);
    try {
      const res = await fetch(`${API}/api/v1/tally/test/${clientId}`, {
        method: "GET",
        headers: { "Content-Type": "application/json", ...authHeader() },
      });
      if (res.ok) {
        const data = await res.json();
        setTestResult({ ok: data.connected === true, message: data?.message || data?.error || "Company connection was not verified." });
      } else {
        const err = await res.json().catch(() => ({}));
        const msg = Array.isArray(err?.detail)
          ? err.detail.map((e: any) => e.msg).join("; ")
          : err?.detail || `Connection failed (${res.status})`;
        setTestResult({ ok: false, message: msg });
      }
    } catch (e: any) {
      setTestResult({ ok: false, message: e?.message || "Could not reach Tally. Make sure Tally is running and the port is open." });
    } finally {
      setTesting(false);
    }
  }

  async function handlePushLedgers() {
    if (!clientId || !company.trim()) return;
    setPushingLedgers(true);
    setPushResult(null);
    try {
      const res = await fetch(`${API}/api/v1/tally/push-ledgers/${clientId}`, {
        method: "POST",
        headers: { ...authHeader() },
      });
      const data = await res.json();
      if (res.ok) {
        const detail = data.errors?.length
          ? `Errors: ${data.errors.map((e: any) => e.ledger).join(", ")}`
          : undefined;
        setPushResult({ ok: true, message: data.message, detail });
      } else {
        setPushResult({ ok: false, message: data.detail || "Failed to push ledgers" });
      }
    } catch (e: any) {
      setPushResult({ ok: false, message: e?.message || "Could not reach server" });
    } finally {
      setPushingLedgers(false);
    }
  }

  const isConfigured = host && port && company.trim();
  const statusInfo = STATUS_STYLE[connectorStatus] ?? STATUS_STYLE["not_installed"];

  return (
    <div style={{ minHeight: "100vh", background: "#f3f5fa" }}>
      <Topbar title="Settings" subtitle="Tally Integration" />

      <div style={{ padding: "var(--workspace-block) var(--workspace-gutter)", maxWidth: "600px", display: "flex", flexDirection: "column", gap: "20px" }}>

        {/* Header card */}
        <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", padding: "20px 24px", display: "flex", alignItems: "center", gap: "14px" }}>
          <div style={{ width: "40px", height: "40px", background: "#eaf0fb", borderRadius: "10px", display: "flex", alignItems: "center", justifyContent: "center", flexShrink: 0 }}>
            <Plug size={18} color="#2f52c4" />
          </div>
          <div>
            <p style={{ fontSize: "14px", fontWeight: 650, color: "#192952", margin: 0 }}>Tally Integration</p>
            <p style={{ fontSize: "12px", color: "#5a6b89", margin: "2px 0 0" }}>
              Configure your Tally connection to post approved vouchers directly into Tally.
            </p>
          </div>
          <div style={{ marginLeft: "auto", display: "flex", flexDirection: "column", alignItems: "flex-end", gap: "4px", flexShrink: 0 }}>
            {isConfigured && (
              <span style={{ display: "flex", alignItems: "center", gap: "5px", fontSize: "12px", color: "#059669", fontWeight: 500 }}>
                <span style={{ width: "7px", height: "7px", borderRadius: "50%", background: "#059669" }} />
                Configured
              </span>
            )}
            {clientId && (
              <span style={{ display: "flex", alignItems: "center", gap: "5px", fontSize: "11.5px", color: statusInfo.color, fontWeight: 500 }}>
                <span style={{ width: "6px", height: "6px", borderRadius: "50%", background: statusInfo.color }} />
                {statusInfo.label}
              </span>
            )}
          </div>
        </div>

        {/* Tally PC assignment */}
        {clientId && (
          <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", overflow: "hidden" }}>
            <div style={{ flexWrap: "wrap", minWidth: 0,  padding: "14px 20px", borderBottom: "1px solid #e3e8f2", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952", display: "flex", alignItems: "center", gap: "8px" }}>
                <Monitor size={14} color="#2f52c4" /> Tally PC
              </span>
              <Link href="/settings/connectors" style={{ fontSize: "12px", color: "#2f52c4", fontWeight: 500, textDecoration: "none" }}>
                Manage Tally PCs →
              </Link>
            </div>
            <div style={{ padding: "16px 24px 20px", display: "flex", flexDirection: "column", gap: "10px" }}>
              <p style={{ fontSize: "12px", color: "#737373", margin: 0, lineHeight: "1.5" }}>
                The Tally PC where this client's books are open. Vouchers for this client are posted through that PC.
              </p>
              {loading ? (
                <div style={{ color: "#5a6b89", fontSize: "12.5px" }}>Loading…</div>
              ) : (
                <select
                  value={connectorId}
                  onChange={e => setConnectorId(e.target.value)}
                  style={{ ...inputStyle, height: "38px" }}
                >
                  <option value="">— Not assigned —</option>
                  {connectors.map(c => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
              )}
              {connectors.length === 0 && !loading && (
                <p style={{ fontSize: "12px", color: "#92400e", margin: 0 }}>
                  No Tally PCs yet. <Link href="/settings/connectors" style={{ color: "#2f52c4" }}>Add one</Link> first.
                </p>
              )}
            </div>
          </div>
        )}

        {/* Config form */}
        <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", overflow: "hidden" }}>
          <div style={{ padding: "14px 20px", borderBottom: "1px solid #e3e8f2" }}>
            <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952" }}>Connection Settings</span>
          </div>
          <div style={{ padding: "20px 24px", display: "flex", flexDirection: "column", gap: "16px" }}>
            {loading && (
              <div style={{ display: "flex", alignItems: "center", gap: "8px", color: "#5a6b89", fontSize: "12.5px" }}>
                <Loader2 size={13} style={{ animation: "spin 1s linear infinite" }} /> Loading settings…
              </div>
            )}
            <Field label="Tally Company Name" required hint="Must match the company name exactly as it appears in Tally">
              <input
                value={mounted ? company : ""}
                onChange={e => { setCompany(e.target.value); setTestError(""); }}
                placeholder="e.g. ABC Trading LLC"
                style={{ ...inputStyle, borderColor: testError ? "#dc2626" : "#e0e0e0" }}
                onFocus={e => (e.target.style.borderColor = testError ? "#dc2626" : "#2f52c4")}
                onBlur={e => (e.target.style.borderColor = testError ? "#dc2626" : "#e0e0e0")}
              />
              {testError && (
                <p style={{ fontSize: "11.5px", color: "#dc2626", margin: "2px 0 0", display: "flex", alignItems: "center", gap: "4px" }}>
                  <AlertCircle size={11} /> {testError}
                </p>
              )}
            </Field>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 260px), 1fr))", gap: "12px" }}>
              <Field label="Tally Host" hint="IP or hostname where Tally is running">
                <input
                  value={mounted ? host : ""}
                  onChange={e => setHost(e.target.value)}
                  placeholder="localhost"
                  style={inputStyle}
                  onFocus={e => (e.target.style.borderColor = "#2f52c4")}
                  onBlur={e => (e.target.style.borderColor = "#e0e0e0")}
                />
              </Field>
              <Field label="Tally Port" hint="Default Tally port is 9000">
                <input
                  type="number"
                  value={mounted ? port : ""}
                  onChange={e => setPort(e.target.value)}
                  placeholder="9000"
                  style={{ ...inputStyle, fontFamily: "monospace" }}
                  onFocus={e => (e.target.style.borderColor = "#2f52c4")}
                  onBlur={e => (e.target.style.borderColor = "#e0e0e0")}
                />
              </Field>
            </div>
            {testResult && (
              <div style={{ display: "flex", alignItems: "flex-start", gap: "10px", padding: "12px 14px", background: testResult.ok ? "#d1fae5" : "#fef2f2", border: `1px solid ${testResult.ok ? "#6ee7b7" : "#fca5a5"}`, borderRadius: "8px" }}>
                {testResult.ok
                  ? <CheckCircle size={14} color="#059669" style={{ flexShrink: 0, marginTop: "1px" }} />
                  : <AlertCircle size={14} color="#dc2626" style={{ flexShrink: 0, marginTop: "1px" }} />
                }
                <span style={{ fontSize: "12.5px", color: testResult.ok ? "#059669" : "#dc2626" }}>{testResult.message}</span>
              </div>
            )}
          </div>
          <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", alignItems: "center", justifyContent: "space-between", padding: "14px 24px", borderTop: "1px solid #e3e8f2" }}>
            <button
              onClick={handleTest}
              disabled={testing}
              style={{ height: "34px", padding: "0 16px", background: "none", border: "1px solid #e0e0e0", borderRadius: "7px", fontSize: "12.5px", color: "#525252", cursor: testing ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
              onMouseEnter={e => { if (!testing) e.currentTarget.style.background = "#f5f5f5"; }}
              onMouseLeave={e => { if (!testing) e.currentTarget.style.background = "none"; }}
            >
              {testing && <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} />}
              {testing ? "Testing…" : "Test Connection"}
            </button>
            <button
              onClick={handleSave}
              disabled={!company.trim() || saving}
              style={{ height: "34px", padding: "0 20px", background: !company.trim() ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: !company.trim() ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
              onMouseEnter={e => { if (company.trim()) e.currentTarget.style.background = "#2444a8"; }}
              onMouseLeave={e => { if (company.trim()) e.currentTarget.style.background = "#2f52c4"; }}
            >
              {saving && <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} />}
              {saved && <CheckCircle size={12} />}
              {saving ? "Saving…" : saved ? "Saved!" : "Save Settings"}
            </button>
          </div>
        </div>

        {/* Push Ledgers card */}
        {clientId && (
          <div style={{ background: "#ffffff", border: "1px solid #e3e8f2", borderRadius: "12px", boxShadow: "0 1px 3px rgba(0,0,0,0.06)", overflow: "hidden" }}>
            <div style={{ padding: "14px 20px", borderBottom: "1px solid #e3e8f2", display: "flex", alignItems: "center", gap: "10px" }}>
              <Database size={14} color="#2f52c4" />
              <span style={{ fontSize: "13px", fontWeight: 600, color: "#192952" }}>Push Ledgers to Tally</span>
            </div>
            <div style={{ padding: "16px 24px 20px", display: "flex", flexDirection: "column", gap: "14px" }}>
              <p style={{ fontSize: "12px", color: "#737373", margin: 0, lineHeight: "1.5" }}>
                Push all active ledgers from your chart of accounts into Tally as masters.
                Existing ledgers are skipped safely — only new ones are created.
              </p>
              {pushResult && (
                <div style={{ display: "flex", alignItems: "flex-start", gap: "10px", padding: "12px 14px", background: pushResult.ok ? "#d1fae5" : "#fef2f2", border: `1px solid ${pushResult.ok ? "#6ee7b7" : "#fca5a5"}`, borderRadius: "8px" }}>
                  {pushResult.ok
                    ? <CheckCircle size={14} color="#059669" style={{ flexShrink: 0, marginTop: "1px" }} />
                    : <AlertCircle size={14} color="#dc2626" style={{ flexShrink: 0, marginTop: "1px" }} />
                  }
                  <div>
                    <span style={{ fontSize: "12.5px", color: pushResult.ok ? "#059669" : "#dc2626", display: "block" }}>{pushResult.message}</span>
                    {pushResult.detail && <span style={{ fontSize: "11.5px", color: "#dc2626", display: "block", marginTop: "3px" }}>{pushResult.detail}</span>}
                  </div>
                </div>
              )}
              <div style={{ flexWrap: "wrap", minWidth: 0,  display: "flex", justifyContent: "flex-end" }}>
                <button
                  onClick={handlePushLedgers}
                  disabled={pushingLedgers || !company.trim()}
                  style={{ height: "34px", padding: "0 20px", background: pushingLedgers || !company.trim() ? "#a5b0f5" : "#2f52c4", color: "#fff", border: "none", borderRadius: "7px", fontSize: "12.5px", fontWeight: 600, cursor: pushingLedgers || !company.trim() ? "not-allowed" : "pointer", fontFamily: "var(--font-family-sans)", display: "flex", alignItems: "center", gap: "6px" }}
                  onMouseEnter={e => { if (!pushingLedgers && company.trim()) e.currentTarget.style.background = "#2444a8"; }}
                  onMouseLeave={e => { if (!pushingLedgers && company.trim()) e.currentTarget.style.background = "#2f52c4"; }}
                >
                  {pushingLedgers && <Loader2 size={12} style={{ animation: "spin 1s linear infinite" }} />}
                  {pushingLedgers ? "Pushing…" : "Push Ledgers to Tally"}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Help card */}
        <div style={{ background: "#f3f5fa", border: "1px solid #e3e8f2", borderRadius: "10px", padding: "14px 18px" }}>
          <p style={{ fontSize: "12px", fontWeight: 600, color: "#525252", margin: "0 0 6px" }}>How to enable Tally gateway</p>
          <ol style={{ margin: 0, paddingLeft: "16px", display: "flex", flexDirection: "column", gap: "4px" }}>
            {[
              "Open Tally on the machine you want to connect to",
              "Go to F12 → Advanced Configuration",
              "Enable 'Tally Gateway Server' and set port to 9000",
              "Make sure the Tally machine is on the same network",
            ].map((step, i) => (
              <li key={i} style={{ fontSize: "12px", color: "#737373" }}>{step}</li>
            ))}
          </ol>
        </div>

      </div>

      {clientId && <CompanyTallySetup clientId={clientId} />}
      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}

export default function TallySettingsPage() {
  return (
    <Suspense fallback={<WorkspaceLoading title="Settings" />}>
      <TallySettingsInner />
    </Suspense>
  );
}
