"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { AlertCircle, Bot, Copy, FileText, MessageSquarePlus, Send, Sparkles, User } from "lucide-react";
import {
  archiveChatConversation, createChatConversation as startConversation,
  getChatConversation, getClients, getPeriods, listChatConversations, postChatMessage,
  addChatNextStep, updateChatNextStep, deleteChatNextStep,
  api, type AssistantMessage, type AssistantScreen, type ChatAction, type ChatConversation, type ChatEvidence, type ChatNextStep, type Client, type Period,
} from "@/lib/api";

const PROMPTS = [
  "What’s left for this period close?",
  "Explain the VAT workpaper and its evidence.",
  "Which client documents are still missing?",
  "Summarize the bank reconciliation differences.",
  "Explain this Tally or connector issue.",
];

const MONTHS: Record<string, number> = {
  january: 1, jan: 1, february: 2, feb: 2, march: 3, mar: 3, april: 4, apr: 4,
  may: 5, june: 6, jun: 6, july: 7, jul: 7, august: 8, aug: 8,
  september: 9, sep: 9, sept: 9, october: 10, oct: 10, november: 11, nov: 11,
  december: 12, dec: 12,
};

function periodMentionedInQuestion(question: string, periods: Period[]): string | undefined {
  const monthMatch = question.match(/\b(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|august|aug|september|sept|sep|october|oct|november|nov|december|dec)\b/i);
  if (!monthMatch) return undefined;
  const month = MONTHS[monthMatch[1].toLowerCase()];
  const yearMatch = question.match(/\b(20\d{2})\b/);
  const year = yearMatch ? Number(yearMatch[1]) : undefined;
  const matches = periods.filter((period) => {
    const start = new Date(`${period.period_start}T00:00:00`);
    const end = new Date(`${period.period_end}T00:00:00`);
    if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return false;
    const targetYear = year ?? start.getFullYear();
    const firstDay = new Date(targetYear, month - 1, 1);
    const lastDay = new Date(targetYear, month, 0);
    return (!year || start.getFullYear() <= year && end.getFullYear() >= year)
      && start <= lastDay && end >= firstDay;
  });
  return matches.length === 1 ? matches[0].id : undefined;
}

type Props = { compact?: boolean; onClose?: () => void };

export function AssistantChat({ compact = false, onClose }: Props) {
  const pathname = usePathname();
  const router = useRouter();
  const [clients, setClients] = useState<Client[]>([]);
  const [periods, setPeriods] = useState<Period[]>([]);
  const [conversations, setConversations] = useState<ChatConversation[]>([]);
  const [clientId, setClientId] = useState("");
  const [periodId, setPeriodId] = useState("");
  const [screenContext, setScreenContext] = useState<AssistantScreen>("auto");
  const [conversationId, setConversationId] = useState("");
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [nextSteps, setNextSteps] = useState<ChatNextStep[]>([]);
  const [nextStepDraft, setNextStepDraft] = useState("");
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadingContext, setLoadingContext] = useState(true);
  const [periodsLoadedFor, setPeriodsLoadedFor] = useState("");
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const [copyNotice, setCopyNotice] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const messageSequence = useRef(0);

  const selectedClient = useMemo(() => clients.find((c) => c.id === clientId), [clients, clientId]);
  const selectedPeriod = useMemo(() => periods.find((p) => p.id === periodId), [periods, periodId]);
  const contextBusy = loadingContext || (!!clientId && periodsLoadedFor !== clientId);

  const refreshConversations = useCallback(async (id?: string) => {
    const rows = await listChatConversations(id || undefined);
    setConversations(rows);
    return rows;
  }, []);

  useEffect(() => {
    let alive = true;
    getClients().then((rows) => {
      if (!alive) return;
      setClients(rows);
      const match = pathname?.match(/^\/clients\/([^/]+)/);
      const routeClient = match?.[1] && rows.some((row) => row.id === match[1]) ? match[1] : "";
      setClientId(routeClient);
    }).catch(() => { if (alive) setError("Couldn’t load your client list. Check your access and try again."); })
      .finally(() => { if (alive) setLoadingContext(false); });
    return () => { alive = false; };
  }, [pathname]);

  useEffect(() => {
    let alive = true;
    Promise.all([
      clientId ? getPeriods(clientId) : Promise.resolve([] as Period[]),
      listChatConversations(clientId || undefined),
    ]).then(([periodRows, threads]) => {
      if (!alive) return;
      setPeriods(periodRows);
      setConversations(threads);
      setPeriodsLoadedFor(clientId);
      const requestedPeriodId = typeof window === "undefined" ? "" : new URLSearchParams(window.location.search).get("period_id") || "";
      const requestedPeriod = periodRows.find((period) => period.id === requestedPeriodId);
      const openPeriods = periodRows.filter((period) => period.status === "OPEN");
      if (requestedPeriod) setPeriodId(requestedPeriod.id);
      else if (openPeriods.length === 1) setPeriodId(openPeriods[0].id);
    })
      .catch(() => { if (alive) { setPeriods([]); setPeriodsLoadedFor(clientId); setError("Couldn’t load accounting periods for this client. Check your access and try again."); } });
    return () => { alive = false; };
  }, [clientId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, loading]);

  const beginNewConversation = () => {
    setConversationId("");
    setMessages([]);
    setNextSteps([]);
    setNextStepDraft("");
    setError("");
    setDraft("");
  };

  const chooseConversation = async (id: string) => {
    if (!id) return beginNewConversation();
    setLoadingContext(true);
    setError("");
    try {
      const selected = await getChatConversation(id);
      setConversationId(selected.id);
      setClientId(selected.client_id || "");
      setPeriodId(selected.period_id || "");
      setScreenContext(selected.screen_context || "auto");
      setMessages(selected.messages || []);
      setNextSteps(selected.next_steps || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn’t open that conversation.");
    } finally { setLoadingContext(false); }
  };

  const ensureConversation = async (effectivePeriodId = periodId, forceNew = false) => {
    if (conversationId && !forceNew) return conversationId;
    const created = await startConversation({
      ...(clientId ? { client_id: clientId } : {}),
      ...(effectivePeriodId ? { period_id: effectivePeriodId } : {}),
      route_context: typeof window === "undefined" ? (pathname || undefined) : `${window.location.pathname}${window.location.search}`,
      screen_context: screenContext,
    });
    setConversationId(created.id);
    await refreshConversations(clientId || undefined);
    return created.id;
  };

  const handleSend = async (text = input) => {
    const content = text.trim();
    if (!content || loading || contextBusy) return;
    setInput("");
    setError("");
    setCopyNotice("");
    messageSequence.current += 1;
    const optimisticId = `local-${messageSequence.current}`;
    const optimistic: AssistantMessage = {
      id: optimisticId, role: "user", content, sources: [], actions: [], created_at: new Date().toISOString(),
    };
    setMessages((current) => [...current, optimistic]);
    setLoading(true);
    try {
      const mentionedPeriodId = clientId ? periodMentionedInQuestion(content, periods) : undefined;
      const effectivePeriodId = mentionedPeriodId || periodId;
      const forceNew = !!mentionedPeriodId && mentionedPeriodId !== periodId;
      if (forceNew) {
        setPeriodId(effectivePeriodId);
        setConversationId("");
        setMessages([optimistic]);
        setNextSteps([]);
        setNextStepDraft("");
        setDraft("");
      }
      const id = await ensureConversation(effectivePeriodId, forceNew);
      const routeContext = typeof window === "undefined" ? (pathname || undefined) : `${window.location.pathname}${window.location.search}`;
      const result = await postChatMessage(id, content, { route_context: routeContext, screen_context: screenContext });
      messageSequence.current += 1;
      const response: AssistantMessage = {
        id: `assistant-${messageSequence.current}`, role: "assistant", content: result.reply,
        sources: result.sources || [], actions: result.actions || [], created_at: new Date().toISOString(),
      };
      setConversationId(result.conversation_id);
      setMessages((current) => [...current, response]);
      await refreshConversations(clientId || undefined);
    } catch (e) {
      setMessages((current) => current.filter((message) => message.id !== optimistic.id));
      setError(e instanceof Error ? e.message : "Couldn’t get an answer. Please try again.");
    } finally { setLoading(false); inputRef.current?.focus(); }
  };

  const archiveCurrent = async () => {
    if (!conversationId) return beginNewConversation();
    try {
      await archiveChatConversation(conversationId);
      setConversations((rows) => rows.filter((row) => row.id !== conversationId));
      beginNewConversation();
    } catch (e) { setError(e instanceof Error ? e.message : "Couldn’t archive this conversation."); }
  };

  const saveNextStep = async () => {
    if (!conversationId || !nextStepDraft.trim() || loading) return;
    try {
      const step = await addChatNextStep(conversationId, nextStepDraft.trim());
      setNextSteps((rows) => [...rows, step]);
      setNextStepDraft("");
      setCopyNotice("Next step saved to this conversation.");
      await refreshConversations(clientId || undefined);
    } catch (e) { setError(e instanceof Error ? e.message : "Couldn’t save this next step."); }
  };

  const toggleNextStep = async (step: ChatNextStep) => {
    if (!conversationId) return;
    try {
      const updated = await updateChatNextStep(conversationId, step.id, !step.completed);
      setNextSteps((rows) => rows.map((row) => row.id === updated.id ? updated : row));
    } catch (e) { setError(e instanceof Error ? e.message : "Couldn’t update this next step."); }
  };

  const removeNextStep = async (step: ChatNextStep) => {
    if (!conversationId) return;
    try {
      await deleteChatNextStep(conversationId, step.id);
      setNextSteps((rows) => rows.filter((row) => row.id !== step.id));
    } catch (e) { setError(e instanceof Error ? e.message : "Couldn’t remove this next step."); }
  };

  const performAction = async (action: ChatAction) => {
    if (action.kind === "navigate" && action.href) {
      router.push(action.href);
      onClose?.();
      return;
    }
    if (action.kind === "copy_text" && action.content) {
      setDraft(action.content);
      setCopyNotice("Draft opened for review. Edit it before copying or sending.");
      return;
    }
    if (action.kind === "prepare_review" && action.client_id) {
      setLoading(true);
      setError("");
      try {
        await api.post(`/api/v1/accounting-review/${encodeURIComponent(action.client_id)}/prepare`, {});
        setCopyNotice("Accounting preparation was queued and recorded. Review the resulting proposals before approval or posting.");
        if (action.href) router.push(action.href);
        onClose?.();
      } catch (e) {
        setError(e instanceof Error ? e.message : "Couldn’t queue accounting preparation. Check your access and try again.");
      } finally { setLoading(false); }
    }
  };

  const copyDraft = async () => {
    try { await navigator.clipboard.writeText(draft); setCopyNotice("Draft copied. Review it before sending to the client."); }
    catch { setCopyNotice("Copy is unavailable here. Select and copy the draft text."); }
  };

  const sourceCard = (source: ChatEvidence) => (
    <a key={source.id} href={source.href || "#"} onClick={(event) => { if (!source.href) event.preventDefault(); else { event.preventDefault(); router.push(source.href); onClose?.(); } }}
      style={{ display: "block", minWidth: compact ? 200 : 240, maxWidth: compact ? 260 : 340, textDecoration: "none", border: "1px solid #e6e8f3", background: "#fff", borderRadius: 9, padding: "8px 10px", color: "#333" }}>
      <div style={{ fontSize: 11, color: "#2f52c4", fontWeight: 700 }}>{source.citation} · {source.type.replaceAll("_", " ")}</div>
      <div style={{ fontSize: 12, fontWeight: 650, marginTop: 3 }}>{source.label}</div>
      {source.detail && <div style={{ fontSize: 11, color: "#727782", marginTop: 3, lineHeight: 1.4 }}>{source.detail}</div>}
      {source.date && <div style={{ fontSize: 10, color: "#9297a1", marginTop: 4 }}>{source.date}</div>}
    </a>
  );

  const header = (
    <header aria-label="Ria" style={{ padding: compact ? "12px 14px" : "14px var(--workspace-gutter)", minHeight: compact ? 56 : 64, display: "flex", alignItems: "center", gap: 10, background: "var(--workspace-banner)", flexWrap: "wrap", borderBottom: "1px solid var(--sidebar-panel)", flexShrink: 0 }}>
      <div style={{ width: 30, height: 30, borderRadius: 9, display: "grid", placeItems: "center", background: "var(--brand-gold)" }}><Sparkles size={15} color="var(--sidebar-navy)" /></div>
      <div style={{ minWidth: 100, flex: 1, overflowWrap: "anywhere" }}>
        <div style={{ fontWeight: 700, fontSize: 13.5, color: "white" }}>Ria</div>
        <div style={{ fontSize: 10.5, color: "var(--sidebar-text)", marginTop: 2 }}>{selectedClient?.name || "Choose client context"}{selectedPeriod ? ` · ${selectedPeriod.label || selectedPeriod.period_start}` : ""}</div>
      </div>
      <select aria-label="Conversation history" value={conversationId} onChange={(e) => chooseConversation(e.target.value)} style={{ maxWidth: compact ? 130 : 240, minWidth: 82, border: "1px solid #e5e7eb", borderRadius: 8, padding: "7px 8px", color: "#50555e", background: "#fff", fontSize: 11 }}>
        <option value="">New chat</option>
        {conversations.map((thread) => <option key={thread.id} value={thread.id}>{thread.title}</option>)}
      </select>
      <button type="button" onClick={beginNewConversation} title="Start a new conversation" style={{ background: "#f0f3f9", color: "#2f52c4", border: 0, borderRadius: 8, padding: 8, display: "grid", placeItems: "center", cursor: "pointer" }}><MessageSquarePlus size={15} /></button>
      {!compact && conversationId && <button type="button" onClick={archiveCurrent} title="Archive this conversation" style={{ border: 0, background: "transparent", color: "white", cursor: "pointer", fontSize: 11 }}>Archive</button>}
    </header>
  );

  return (
    <div style={{ height: compact ? "100%" : "calc(100dvh - 64px)", minHeight: compact ? 400 : 480, display: "flex", flexDirection: "column", background: "#f9fafc", overflow: "hidden" }}>
      {header}
      <div style={{ padding: compact ? "10px 12px" : "10px 28px", background: "#fff", borderBottom: "1px solid #f0f0f0", display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", flexShrink: 0 }}>
        <label style={{ fontSize: 10, color: "#89909b", fontWeight: 700 }}>CLIENT</label>
        <select aria-label="Selected client" value={clientId} onChange={(e) => { setClientId(e.target.value); setPeriodId(""); beginNewConversation(); }} style={{ width: compact ? "100%" : 250, maxWidth: "100%", border: "1px solid #e2e4ea", borderRadius: 8, padding: "8px 10px", background: "#fff", color: "#30343b", fontSize: 12 }}>
          <option value="">General Jaxfor Finance help</option>
          {clients.map((client) => <option key={client.id} value={client.id}>{client.name}</option>)}
        </select>
        <label style={{ fontSize: 10, color: "#89909b", fontWeight: 700 }}>PERIOD</label>
        <select aria-label="Selected accounting period" value={periodId} disabled={!clientId || periods.length === 0} onChange={(e) => { setPeriodId(e.target.value); beginNewConversation(); }} style={{ width: compact ? "100%" : 200, maxWidth: "100%", border: "1px solid #e2e4ea", borderRadius: 8, padding: "8px 10px", background: "#fff", color: "#30343b", fontSize: 12 }}>
          <option value="">No period selected</option>
          {periods.map((period) => <option key={period.id} value={period.id}>{period.label || `${period.period_start} – ${period.period_end}`} · {period.status}</option>)}
        </select>
        {selectedClient && <span style={{ fontSize: 10, color: "#9297a1" }}>Answers use only records you can access for this client.</span>}
        <label htmlFor="assistant-screen" style={{ fontSize: 10, color: "#89909b", fontWeight: 700 }}>SCREEN</label>
        <select id="assistant-screen" aria-label="Screen you want help with" value={screenContext} onChange={(e) => { setScreenContext(e.target.value as AssistantScreen); beginNewConversation(); }} style={{ width: compact ? "100%" : 220, maxWidth: "100%", border: "1px solid #e2e4ea", borderRadius: 8, padding: "8px 10px", background: "#fff", color: "#30343b", fontSize: 12 }}>
          <option value="auto">Use current Jaxfor Finance screen</option>
          <option value="tally_gateway">Tally: Gateway</option>
          <option value="tally_ledger_create">Tally: Create a ledger</option>
          <option value="tally_ledger_report">Tally: Ledger report</option>
          <option value="tally_voucher">Tally: Voucher entry</option>
          <option value="tally_connector">Jaxfor Finance: Tally connection</option>
        </select>
      </div>
      <div style={{ flex: 1, overflowY: "auto", padding: compact ? 12 : "22px max(24px, calc((100% - 850px)/2))", display: "flex", flexDirection: "column", gap: 14 }}>
        {contextBusy && <div style={{ padding: 10, color: "#888", fontSize: 12 }}>Loading your workspace…</div>}
        {!!conversationId && <section aria-label="Saved next steps" style={{ border: "1px solid #e4e7f0", borderRadius: 10, background: "#fff", padding: 11 }}>
          <div style={{ fontSize: 11, fontWeight: 700, color: "#353a45", marginBottom: 7 }}>Next steps · saved with this conversation</div>
          {nextSteps.map((step) => <div key={step.id} style={{ display: "flex", alignItems: "center", gap: 7, padding: "5px 0", borderTop: "1px solid #f0f1f5" }}>
            <input type="checkbox" aria-label={`Mark ${step.text} ${step.completed ? "incomplete" : "complete"}`} checked={step.completed} onChange={() => void toggleNextStep(step)} />
            <span style={{ flex: 1, fontSize: 11, color: step.completed ? "#969ba5" : "#414650", textDecoration: step.completed ? "line-through" : "none" }}>{step.text}</span>
            <button type="button" onClick={() => void removeNextStep(step)} aria-label={`Remove ${step.text}`} style={{ border: 0, background: "transparent", color: "#858b96", cursor: "pointer", fontSize: 10 }}>Remove</button>
          </div>)}
          <form onSubmit={(event) => { event.preventDefault(); void saveNextStep(); }} style={{ display: "flex", gap: 7, marginTop: 8 }}>
            <input value={nextStepDraft} onChange={(event) => setNextStepDraft(event.target.value)} maxLength={300} aria-label="Add a next step" placeholder="Add an agreed next step…" style={{ flex: 1, minWidth: 0, border: "1px solid #e2e4ea", borderRadius: 7, padding: "7px 9px", fontSize: 11 }} />
            <button type="submit" disabled={!nextStepDraft.trim()} style={{ border: 0, borderRadius: 7, padding: "7px 10px", background: nextStepDraft.trim() ? "#2f52c4" : "#e6e8ee", color: "white", cursor: nextStepDraft.trim() ? "pointer" : "not-allowed", fontSize: 10.5 }}>Save</button>
          </form>
        </section>}
        {!messages.length && !contextBusy && <div style={{ maxWidth: 650, width: "100%", margin: "auto", textAlign: "center", padding: compact ? "12px 0" : "40px 0" }}>
          <div style={{ width: 48, height: 48, borderRadius: 15, background: "#eaf0fb", display: "grid", placeItems: "center", margin: "0 auto 14px" }}><Bot size={23} color="#2f52c4" /></div>
          <div style={{ fontWeight: 700, fontSize: compact ? 14 : 17, color: "#17191d" }}>Hi, I’m Ria. How can I help?</div>
          <p style={{ color: "#858b96", fontSize: 12, lineHeight: 1.5, margin: "7px auto 16px", maxWidth: 490 }}>Choose a client and period for evidence-backed close support. Answers show the Jaxfor Finance records used; proposed work stays in draft until you review it.</p>
          <div style={{ display: "flex", flexDirection: "column", gap: 7, maxWidth: 520, margin: "0 auto" }}>
            {PROMPTS.map((prompt) => <button key={prompt} type="button" onClick={() => handleSend(prompt)} style={{ textAlign: "left", border: "1px solid #e6e8ef", background: "#fff", borderRadius: 9, padding: "9px 12px", fontSize: 11.5, color: "#515762", cursor: "pointer" }}>{prompt}</button>)}
          </div>
        </div>}
        {messages.map((message) => <div key={message.id} style={{ display: "flex", gap: 9, alignItems: "flex-start", flexDirection: message.role === "user" ? "row-reverse" : "row" }}>
          <div style={{ flexShrink: 0, width: 26, height: 26, borderRadius: 50, background: message.role === "user" ? "#2f52c4" : "#eaf0fb", display: "grid", placeItems: "center" }}>{message.role === "user" ? <User size={12} color="#fff" /> : <Bot size={13} color="#2f52c4" />}</div>
          <div style={{ maxWidth: compact ? "88%" : "82%", minWidth: 0 }}>
            <div style={{ padding: "10px 13px", borderRadius: message.role === "user" ? "13px 4px 13px 13px" : "4px 13px 13px 13px", background: message.role === "user" ? "#2f52c4" : "#fff", border: message.role === "assistant" ? "1px solid #e9eaf0" : "none", color: message.role === "user" ? "#fff" : "#252830", fontSize: compact ? 12 : 13, lineHeight: 1.6, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{message.content}</div>
            {message.role === "assistant" && !!message.sources?.length && <div style={{ display: "flex", gap: 7, overflowX: "auto", padding: "8px 2px 3px" }}>{message.sources.map(sourceCard)}</div>}
            {message.role === "assistant" && !!message.actions?.length && <div style={{ display: "flex", gap: 6, flexWrap: "wrap", paddingTop: 6 }}>{message.actions.map((action) => <button key={action.id} type="button" onClick={() => performAction(action)} style={{ border: "1px solid #dce1ff", borderRadius: 8, padding: "7px 9px", background: "#f6f7ff", color: "#485bd7", fontSize: 10.5, fontWeight: 650, cursor: "pointer" }}>{action.label}</button>)}</div>}
          </div>
        </div>)}
        {loading && <div style={{ padding: "10px 13px", background: "#fff", border: "1px solid #e9eaf0", borderRadius: 10, color: "#7b8190", fontSize: 12, alignSelf: "flex-start" }}>Checking the selected Jaxfor Finance records…</div>}
        {error && <div role="alert" style={{ display: "flex", alignItems: "center", gap: 8, background: "#fff5f5", color: "#bd3434", border: "1px solid #f2cccc", padding: "9px 11px", borderRadius: 8, fontSize: 11 }}><AlertCircle size={14} />{error}</div>}
        {draft && <div style={{ border: "1px solid #cfd5ff", borderRadius: 10, background: "#fff", padding: 12 }}><div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, fontSize: 12, color: "#303545" }}><FileText size={14} color="#2f52c4" /> Draft for your review</div><textarea aria-label="Draft client request" value={draft} onChange={(e) => setDraft(e.target.value)} rows={6} style={{ width: "100%", marginTop: 8, border: "1px solid #e2e4ea", borderRadius: 8, padding: 9, font: "inherit", fontSize: 11, lineHeight: 1.5, resize: "vertical" }} /><button type="button" onClick={copyDraft} style={{ marginTop: 7, display: "inline-flex", alignItems: "center", gap: 6, border: 0, borderRadius: 7, padding: "7px 10px", background: "#2f52c4", color: "white", cursor: "pointer", fontSize: 11 }}><Copy size={12} />Copy draft</button>{copyNotice && <div style={{ marginTop: 7, fontSize: 10.5, color: "#737a89" }}>{copyNotice}</div>}</div>}
        <div ref={bottomRef} />
      </div>
      <div style={{ flexShrink: 0, padding: compact ? "10px 12px 7px" : "13px 24px 16px", background: "#fff", borderTop: "1px solid #e9e9e9" }}>
        <div style={{ display: "flex", gap: 8, alignItems: "flex-end", maxWidth: 900, margin: "0 auto" }}>
          <textarea ref={inputRef} aria-label="Message Ria" value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void handleSend(); } }} placeholder={selectedClient ? `Ask about ${selectedClient.name}…` : "Ask about Jaxfor Finance, Tally, VAT, or accounting…"} rows={1} style={{ flex: 1, minHeight: 39, maxHeight: 110, resize: "vertical", border: "1px solid #e1e3e9", borderRadius: 10, padding: "10px 12px", outlineColor: "#2f52c4", font: "inherit", fontSize: 12, lineHeight: 1.5 }} />
          <button type="button" onClick={() => void handleSend()} disabled={!input.trim() || loading || contextBusy} aria-label="Send message" style={{ width: 39, height: 39, display: "grid", placeItems: "center", flexShrink: 0, border: 0, borderRadius: 10, background: input.trim() && !loading && !contextBusy ? "#2f52c4" : "#e6e8ee", cursor: input.trim() && !loading && !contextBusy ? "pointer" : "not-allowed" }}><Send size={15} color={input.trim() && !loading && !contextBusy ? "#fff" : "#999"} /></button>
        </div>
        {copyNotice && !draft && <div style={{ textAlign: "center", fontSize: 10, color: "#6e7480", marginTop: 5 }}>{copyNotice}</div>}
        <div style={{ textAlign: "center", fontSize: 9.5, color: "#a0a5ad", marginTop: 6 }}>Jaxfor Finance evidence is shown with answers. Review work before saving; approvals, Tally posting, and filing remain separate.</div>
      </div>
    </div>
  );
}
