import { authHeaders, clearToken } from "./auth";

const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(),
      ...(options.headers ?? {}),
    },
  });

  if (res.status === 401) {
    clearToken();
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Request failed" }));
    const detail = err.detail;
    const message = typeof detail === "string" ? detail : Array.isArray(detail)
      ? detail.map((item: { loc?: string[]; msg?: string }) => `${item.loc?.slice(1).join(".") || "Request"}: ${item.msg || "Invalid value"}`).join("; ")
      : detail?.message || "The request needs attention. Review the highlighted requirements.";
    const blockers = detail?.blocking_issues || detail?.comparison?.blocking_issues;
    throw new Error(Array.isArray(blockers) && blockers.length ? `${message}: ${blockers.join("; ")}` : message);
  }

  return res.json();
}

export const api = {
  get: <T>(path: string, signal?: AbortSignal) => request<T>(path, { signal }),
  post: <T>(path: string, body: unknown) =>
    request<T>(path, { method: "POST", body: JSON.stringify(body) }),
  put: <T>(path: string, body: unknown) =>
    request<T>(path, { method: "PUT", body: JSON.stringify(body) }),
  patch: <T>(path: string, body: unknown) =>
    request<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  delete: <T>(path: string) => request<T>(path, { method: "DELETE" }),
};

// ── Auth ──────────────────────────────────────────────────────────────────────
export interface LoginResponse {
  access_token: string;
  token_type: string;
  user_id: string;
  email: string;
  full_name?: string;
  role: string;
  tenant_id?: string | null;
}

export function login(email: string, password: string) {
  return api.post<LoginResponse>("/api/v1/auth/login", { email, password });
}

// ── Clients ───────────────────────────────────────────────────────────────────
export interface Client {
  id: string;
  name: string;
  trn: string;
  type: string;
  industry?: string;
  contact_name?: string;
  contact_email?: string;
  contact_phone?: string;
  status: string;
  docs: number;
  lastActivity: string;
  // Tally mapping
  tally_host?: string;
  tally_port?: number;
  tally_company?: string;
  tally_connected?: boolean;
  tally_last_sync?: string;
  tally_connector_status?: string;
  // Onboarding
  opening_balances_posted_at?: string | null;
  masters?: MastersSyncResult;
  // legacy compat
  email?: string;
  phone?: string;
  address?: string;
  vatPeriod?: string;
  registrationDate?: string;
  contactPerson?: string;
}

export interface CreateClientPayload {
  name: string;
  trn: string;
  type: string;
  industry?: string;
  contact_name?: string;
  contact_email?: string;
  contact_phone?: string;
}

export interface TallyMappingPayload {
  tally_host: string;
  tally_port: number;
  tally_company: string;
  [key: string]: unknown;
}

export function getClients() {
  return api.get<Client[]>("/api/v1/clients/");
}

export function getClientById(id: string) {
  return api.get<Client>(`/api/v1/clients/${id}`);
}

export function createClient(payload: CreateClientPayload) {
  return api.post<Client>("/api/v1/clients/", payload);
}

export function updateClient(id: string, payload: Partial<CreateClientPayload>) {
  return api.put<Client>(`/api/v1/clients/${id}`, payload);
}

export function deleteClient(id: string) {
  return api.delete<{ ok: boolean }>(`/api/v1/clients/${id}`);
}

export function updateTallyMapping(id: string, payload: TallyMappingPayload) {
  return api.put<Client>(`/api/v1/clients/${id}/tally-mapping`, payload);
}

export interface MastersSyncResult {
  db_seeded?: number;
  tally_connected?: boolean;
  created?: number;
  already_exists?: number;
  errors?: string[];
  error?: string;
}

export interface OpeningLinePayload {
  ledger: string;
  group: string;
  type: "debit" | "credit";
  amount: number;
}

export interface OpeningBalancesPayload {
  books_begin: string; // YYYY-MM-DD
  lines: OpeningLinePayload[];
  narration?: string;
}

export interface OpeningBalancesResult {
  status: string;
  company: string;
  books_begin: string;
  total: number;
}

export function postOpeningBalances(clientId: string, payload: OpeningBalancesPayload) {
  return api.post<OpeningBalancesResult>(
    `/api/v1/clients/${clientId}/opening-balances`, payload
  );
}

export function testTallyConnection(id: string) {
  return api.post<{ connected: boolean; company_list: string[]; error?: string }>(
    `/api/v1/clients/${id}/test-tally-connection`, {}
  );
}

// ── Tally Settings (DB-backed per-client) ─────────────────────────────────────
export interface TallySettings {
  tally_host?: string;
  tally_port?: number;
  tally_company?: string;
  tally_connector_status?: string;
}

export function getTallySettings(clientId: string) {
  return api.get<TallySettings>(`/api/v1/tally/settings/${clientId}`);
}

export function updateTallySettings(clientId: string, payload: Partial<TallySettings>) {
  return api.patch<TallySettings>(`/api/v1/tally/settings/${clientId}`, payload);
}

// ── Documents ─────────────────────────────────────────────────────────────────
export interface Document {
  declared_side?: string | null;
  id: string;
  name: string;
  file_name?: string;
  client: string;
  client_id?: string;
  type: string;
  document_type?: string;
  status: string;
  confidence: number;
  confidence_score?: number;
  uploaded: string;
  created_at?: string;
}

export function getDocuments(clientId?: string) {
  const qs = clientId ? `?client_id=${clientId}` : "";
  return api.get<Document[]>(`/api/v1/documents/${qs}`);
}

export async function getClientDocuments(clientId: string): Promise<Document[]> {
  return api.get<Document[]>(`/api/v1/documents/client/${clientId}`);
}

export async function getClientVouchers(clientId: string): Promise<Voucher[]> {
  return api.get<Voucher[]>(`/api/v1/vouchers/client/${clientId}`);
}

export async function uploadDocument(file: File, clientId?: string): Promise<Document> {
  const formData = new FormData();
  formData.append("file", file);
  if (clientId) formData.append("client_id", clientId);

  const headers = authHeaders();
  const qs = clientId ? `?client_id=${encodeURIComponent(clientId)}` : "";
  const res = await fetch(`${BASE}/api/v1/documents/upload${qs}`, {
    method: "POST",
    headers,
    body: formData,
  });

  if (res.status === 401) {
    clearToken();
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Upload failed" }));
    throw new Error(err.detail ?? "Upload failed");
  }
  return res.json();
}

export async function assignDocumentClient(docId: string, clientId: string | null): Promise<void> {
  await api.patch(`/api/v1/documents/${docId}/assign-client`, { client_id: clientId });
}

// ── Vouchers ──────────────────────────────────────────────────────────────────
export interface LedgerEntry {
  ledger_name: string;
  is_debit: boolean;
  amount: number;
}

export interface Voucher {
  id: string;
  db_id: number;
  client_id: string;
  client?: string;
  client_name?: string;
  document_id: number;
  voucher_type: string;
  voucher_date: string;
  party_name: string;
  narration: string | null;
  reference_number?: string | null;
  voucher_number?: string | null;
  amount: number;
  currency: string;
  description?: string;
  display_amount: string;
  type?: string;
  ledger_entries: LedgerEntry[];
  approved_entries: LedgerEntry[];
  ai_suggested_data: Record<string, unknown>;
  confidence_score: number;
  status: string;
  raw_status?: string;
  tally_linked_posting?: Record<string, unknown> | null;
  tally_voucher_id?: string | null;
  rejection_reason: string;
  reviewed_by: string;
  reviewed_at: string;
  tally_voucher_no: string;
  tally_posted_at: string;
  created_at: string;
  updated_at: string;
}

export interface CreateVoucherPayload {
  client_id: string;
  amount: number;
  voucher_type: string;
  narration: string;
  voucher_date: string;
}

export interface VoucherFilters {
  status?: string;
  client?: string;
  voucher_type?: string;
  client_id?: number;
  include_voided?: boolean;
}

export function getVouchers(filters?: VoucherFilters) {
  const params = new URLSearchParams();
  if (filters?.status) params.set("status", filters.status);
  if (filters?.client) params.set("client", filters.client);
  if (filters?.voucher_type) params.set("voucher_type", filters.voucher_type);
  if (filters?.client_id) params.set("client_id", String(filters.client_id));
  if (filters?.include_voided) params.set("include_voided", "true");
  const q = params.toString();
  return api.get<Voucher[]>(`/api/v1/vouchers/${q ? `?${q}` : ""}`);
}

export function getVoucherById(id: string) {
  return api.get<Voucher>(`/api/v1/vouchers/${id}`);
}

export function deleteVoucher(id: string) {
  return api.delete<{ deleted: string; status: string; retained: boolean }>(`/api/v1/vouchers/${id}`);
}

export function createVoucher(payload: CreateVoucherPayload) {
  return api.post<Voucher>("/api/v1/vouchers/", payload);
}

export function approveVoucher(id: string, approvedBy = "ca_admin") {
  return api.post<Voucher>(`/api/v1/vouchers/${id}/approve`, { approved_by: approvedBy, entries: null });
}

export function rejectVoucher(id: string, reason: string) {
  return api.put<Voucher>(`/api/v1/vouchers/${id}/reject`, { reason });
}

export function submitVoucher(id: string) {
  return api.put<Voucher>(`/api/v1/vouchers/${id}/submit`, {});
}

export function updateVoucherEntries(id: string, entries: LedgerEntry[], expectedUpdatedAt: string) {
  return api.post<Voucher>(`/api/v1/vouchers/${id}/update-entries`, { entries, expected_updated_at: expectedUpdatedAt });
}

export function postVoucherToTally(id: string) {
  return api.post<{ success: boolean; voucher_no?: string; message: string }>(
    `/api/v1/vouchers/${id}/post-to-tally`, {}
  );
}

export function getVoucherAuditLog(id: string) {
  return api.get<AuditLogEntry[]>(`/api/v1/vouchers/${id}/audit-log`);
}

// ── Review Queue ──────────────────────────────────────────────────────────────
export interface ReviewQueueItem {
  type: "voucher" | "document";
  id: string;
  client: string;
  description: string;
  amount?: string;
  status: string;
  priority: string;
  created_at: string;
}

export interface AuditLogEntry {
  id: number;
  entity_type: string;
  entity_id: string;
  action: string;
  actor: string;
  details: Record<string, unknown>;
  client: string;
  created_at: string;
}

export function getReviewQueue() {
  return api.get<ReviewQueueItem[]>("/api/v1/review-queue/");
}

export function getAuditLog() {
  return api.get<AuditLogEntry[]>("/api/v1/review-queue/audit-log/");
}

// ── Settings / Users ──────────────────────────────────────────────────────────
export interface AppUser {
  id: number;
  email: string;
  full_name: string;
  role: string;
  is_active: boolean;
  created_at: string;
}

export interface CreateUserPayload {
  email: string;
  full_name: string;
  password: string;
  role: string;
  [key: string]: unknown;
}

export function getUsers() {
  return api.get<AppUser[]>("/api/v1/settings/users/");
}

export function createUser(payload: CreateUserPayload) {
  return api.post<AppUser>("/api/v1/settings/users", payload);
}

export function updateUser(id: number, payload: Partial<CreateUserPayload & { is_active: boolean }>) {
  return api.put<AppUser>(`/api/v1/settings/users/${id}`, payload);
}

export function deleteUser(id: number) {
  return api.delete<{ ok: boolean }>(`/api/v1/settings/users/${id}`);
}

// ── Chat ──────────────────────────────────────────────────────────────────────
export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface ChatResponse {
  conversation_id: string;
  reply: string;
  sources: ChatEvidence[];
  actions: ChatAction[];
}

export interface ChatEvidence {
  id: string;
  citation: string;
  type: string;
  label: string;
  date?: string | null;
  detail?: string;
  href?: string;
}

export interface ChatAction {
  id: string;
  label: string;
  kind: "navigate" | "copy_text" | "prepare_review";
  href?: string;
  content?: string;
  client_id?: string;
}

export type AssistantScreen = "auto" | "tally_gateway" | "tally_ledger_create" | "tally_ledger_report" | "tally_voucher" | "tally_connector";

export interface AssistantMessage extends ChatMessage {
  id: string;
  sources: ChatEvidence[];
  actions: ChatAction[];
  created_at: string;
}

export interface ChatConversation {
  id: string;
  client_id?: string | null;
  period_id?: string | null;
  title: string;
  route_context?: string | null;
  screen_context?: AssistantScreen | null;
  next_steps?: ChatNextStep[];
  created_at: string;
  updated_at: string;
  messages?: AssistantMessage[];
}

export interface ChatNextStep {
  id: string;
  text: string;
  completed: boolean;
  created_at: string;
}

export function listChatConversations(clientId?: string) {
  const query = clientId ? `?client_id=${encodeURIComponent(clientId)}` : "";
  return api.get<ChatConversation[]>(`/api/v1/chat/conversations${query}`);
}

export function createChatConversation(payload: { client_id?: string; period_id?: string; route_context?: string; screen_context?: AssistantScreen }) {
  return api.post<ChatConversation>("/api/v1/chat/conversations", payload);
}

export function getChatConversation(id: string) {
  return api.get<ChatConversation>(`/api/v1/chat/conversations/${encodeURIComponent(id)}`);
}

export function archiveChatConversation(id: string) {
  return api.delete<{ ok: boolean }>(`/api/v1/chat/conversations/${encodeURIComponent(id)}`);
}

export function addChatNextStep(id: string, text: string) {
  return api.post<ChatNextStep>(`/api/v1/chat/conversations/${encodeURIComponent(id)}/next-steps`, { text });
}

export function updateChatNextStep(id: string, stepId: string, completed: boolean) {
  return api.patch<ChatNextStep>(`/api/v1/chat/conversations/${encodeURIComponent(id)}/next-steps/${encodeURIComponent(stepId)}`, { completed });
}

export function deleteChatNextStep(id: string, stepId: string) {
  return api.delete<{ ok: boolean }>(`/api/v1/chat/conversations/${encodeURIComponent(id)}/next-steps/${encodeURIComponent(stepId)}`);
}

export function postChatMessage(id: string, content: string, context?: { route_context?: string; screen_context?: AssistantScreen }) {
  return api.post<ChatResponse>(`/api/v1/chat/conversations/${encodeURIComponent(id)}/messages`, { content, ...context });
}

// ── Financial Reports ──────────────────────────────────────────────────────────
export interface ReportEntry {
  ledger: string;
  opening_dr?: number | null;
  opening_cr?: number | null;
  transactions_dr?: number | null;
  transactions_cr?: number | null;
  closing_dr?: number;
  closing_cr?: number;
  amount?: number;
  name?: string;
}

export interface TrialBalanceGroup {
  name: string;
  entries: ReportEntry[];
}

export interface TrialBalanceReport {
  report_type: "trial_balance";
  period: string;
  generated_at: string;
  source: "tally_live";
  client_id: string;
  client_name: string;
  groups: TrialBalanceGroup[];
  totals: { debit: number; credit: number };
}

export interface PLReport {
  report_type: "profit_loss";
  period: string;
  generated_at: string;
  source: "tally_live";
  client_id: string;
  client_name: string;
  income: { name: string; amount: number }[];
  expenses: { name: string; amount: number }[];
  total_income: number;
  total_expenses: number;
  gross_profit: number;
  net_profit: number;
}

export function getTrialBalance(clientId: string, fromDate?: string, toDate?: string, signal?: AbortSignal) {
  const p = new URLSearchParams({ client_id: clientId, report_type: "trial_balance" });
  if (fromDate) p.set("from_date", fromDate);
  if (toDate) p.set("to_date", toDate);
  return api.get<TrialBalanceReport>(`/api/v1/reports/tally?${p}`, signal);
}

export function getPLReport(clientId: string, fromDate?: string, toDate?: string, signal?: AbortSignal) {
  const p = new URLSearchParams({ client_id: clientId, report_type: "profit_loss" });
  if (fromDate) p.set("from_date", fromDate);
  if (toDate) p.set("to_date", toDate);
  return api.get<PLReport>(`/api/v1/reports/tally?${p}`, signal);
}

// ── Bank Reconciliation ────────────────────────────────────────────────────────
export interface BankTransaction {
  id: string;
  date: string;
  description: string;
  reference?: string | null;
  debit: number;
  credit: number;
  balance: number;
  matched: boolean;
  tally_ref: string | null;
  suggested?: string | null;
  suggested_voucher_id?: string | null;
  suggested_voucher?: { reference: string; party: string; date: string; amount: number; status: string; verified: boolean; bill_ref?: string | null } | null;
}

export interface ReconciliationSummary {
  total: number;
  matched: number;
  unmatched: number;
  total_credits: number;
  total_debits: number;
  opening_balance: number | null;
  closing_balance: number;
}

export interface OutstandingBankItem {
  voucher_id: string;
  reference?: string | null;
  date: string;
  movement: number;
  kind: string;
  reviewed: boolean;
  source_document_id?: string | null;
  reason?: string;
  evidence_relevance_confirmed?: boolean;
}

export interface Reconciliation {
  workflow?: { error?: string; movements?: number; opening?: number | string; closing?: number | string;
    issues?: string[]; review?: Record<string,string> } | null;
  final_brs?: {
    company: string; account: string; start: string; end: string; approved_by: string;
    approved_at: string; source: string; opening: string; book_opening: string;
    bridge: NonNullable<Reconciliation["book_reconciliation"]>;
    lines: {date:string; reference:string; movement:string; voucher_id:string; voucher:string; tally_id:string}[];
  } | null;
  id: string;
  client_id: string;
  client_name: string;
  filename: string;
  source_document_id?: string | null;
  uploaded_at: string;
  status: string;
  transactions: BankTransaction[];
  summary: ReconciliationSummary;
  book_reconciliation?: { available: boolean; balanced: boolean; book_balance?: number; statement_balance?: number; adjusted_book_balance?: number; variance?: number; all_reviewed?: boolean; error?: string; outstanding?: OutstandingBankItem[] };
  statement_balance_check?: { opening: number; net_movement: number; expected_closing: number; statement_closing: number; difference: number; balanced: boolean } | null;
}

export async function uploadBankStatement(clientId: string, file: File, bankLedger?: string): Promise<Reconciliation> {
  const formData = new FormData();
  formData.append("file", file);
  const headers = authHeaders();
  const res = await fetch(`${BASE}/api/v1/bank-reconciliation/upload?client_id=${clientId}${bankLedger ? `&bank_ledger=${encodeURIComponent(bankLedger)}` : ""}`, {
    method: "POST", headers, body: formData,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Upload failed" }));
    throw new Error(err.detail ?? "Upload failed");
  }
  return res.json();
}

export function getReconciliation(id: string) {
  return api.get<Reconciliation>(`/api/v1/bank-reconciliation/${id}`);
}

export function refreshReconciliationMatches(id: string) {
  return api.post<Reconciliation>(`/api/v1/bank-reconciliation/${id}/refresh-matches`, {});
}

export function getReconciliationsByClient(clientId: string) {
  return api.get<Array<{ id: string; period_start: string; period_end: string; bank_account: string; status: string }>>(`/api/v1/bank-reconciliation/client/${clientId}`);
}

export function updateReconciliation(
  id: string,
  payload: Partial<{ status: string; bank_account: string; statement_balance: number }>
) {
  return api.patch<Reconciliation>(`/api/v1/bank-reconciliation/${id}`, payload);
}

export function deleteReconciliation(id: string) {
  return api.delete<{ ok: boolean }>(`/api/v1/bank-reconciliation/${id}`);
}

export function matchTransaction(recId: string, transactionId: string, tallyRef: string, reason?: string) {
  return api.post<Reconciliation>(`/api/v1/bank-reconciliation/${recId}/match`, {
    transaction_id: transactionId,
    tally_ref: tallyRef,
    reason,
  });
}

export function unmatchTransaction(recId: string, transactionId: string) {
  return api.post<Reconciliation>(`/api/v1/bank-reconciliation/${recId}/unmatch?transaction_id=${encodeURIComponent(transactionId)}`, {});
}

// ── Month-end Checklist ────────────────────────────────────────────────────────
export interface ChecklistItem {
  id: string;
  category: string;
  task: string;
  description: string;
  priority: "high" | "medium" | "low";
  status: "pending" | "complete" | "na";
  completed_by: string | null;
  completed_at: string | null;
  notes: string;
}

export interface ChecklistSummary {
  total: number;
  complete: number;
  pending: number;
  na: number;
}

export interface Checklist {
  client_id: string;
  period: string;
  items: ChecklistItem[];
  summary: ChecklistSummary;
}

export function getChecklist(clientId: string, period?: string) {
  const p = new URLSearchParams();
  if (period) p.set("period", period);
  return api.get<Checklist>(`/api/v1/checklist/${clientId}?${p}`);
}

export function updateChecklistItem(
  clientId: string,
  itemId: string,
  status: "pending" | "complete" | "na",
  period?: string,
  notes?: string
) {
  const p = new URLSearchParams();
  if (period) p.set("period", period);
  return api.put<Checklist>(`/api/v1/checklist/${clientId}/${itemId}?${p}`, { status, notes });
}

export function resetChecklist(clientId: string, period?: string) {
  const p = new URLSearchParams();
  if (period) p.set("period", period);
  return api.post<Checklist>(`/api/v1/checklist/${clientId}/reset?${p}`, {});
}

// ── Tenants (super_admin) ──────────────────────────────────────────────────────
export interface TenantSummary {
  id: string;
  name: string;
  slug: string;
  contact_email?: string;
  plan: string;
  is_active: boolean;
  user_count: number;
  client_count: number;
  created_at: string;
}

export interface CreateTenantPayload {
  name: string;
  contact_email?: string;
  contact_phone?: string;
  plan?: string;
  notes?: string;
  admin_email: string;
  admin_password: string;
  admin_full_name?: string;
}

export function getTenants() {
  return api.get<TenantSummary[]>("/api/v1/tenants/");
}

export function createTenant(payload: CreateTenantPayload) {
  return api.post<{ id: string; name: string; admin_email: string; message: string }>("/api/v1/tenants", payload);
}

export function updateTenant(
  id: string,
  payload: Partial<{ name: string; plan: string; is_active: boolean; notes: string }>
) {
  return api.patch<TenantSummary>(`/api/v1/tenants/${id}`, payload);
}

export function deleteTenant(id: string) {
  return api.delete<void>(`/api/v1/tenants/${id}`);
}

// ── Dashboard ─────────────────────────────────────────────────────────────────
export interface DashboardStats {
  activeClients: number;
  documents: number;
  vouchers: number;
  complianceAlerts: number;
}

export interface ActivityItem {
  client: string;
  action: string;
  time: string;
  status: "success" | "warning" | "danger" | "default";
}

export interface DashboardExtraStats {
  pendingVouchers?: number;
  submittedVouchers?: number;
  approvedVouchers?: number;
  postedVouchers?: number;
  rejectedVouchers?: number;
  tallyConnected?: number;
  reviewDocs?: number;
}

export interface DashboardData {
  stats: DashboardStats;
  recentActivity: ActivityItem[];
  extraStats?: DashboardExtraStats;
}

export function getDashboard(): Promise<DashboardData> {
  return api.get<DashboardData>("/api/v1/dashboard");
}

// ── Ledgers ───────────────────────────────────────────────────────────────────
export interface Ledger {
  id: string;
  name: string;
  tally_name: string;
  group?: string;
  description?: string;
  is_active: boolean;
}

export function getLedgers(): Promise<Ledger[]> {
  return api.get<Ledger[]>("/api/v1/ledgers/");
}

export function createLedger(payload: {
  name: string;
  tally_name: string;
  group?: string;
  description?: string;
}) {
  return api.post<Ledger>("/api/v1/ledgers/", payload);
}

export function updateLedger(id: string, payload: Partial<Ledger>) {
  return api.patch<Ledger>(`/api/v1/ledgers/${id}`, payload);
}

export function deleteLedger(id: string) {
  return api.delete<void>(`/api/v1/ledgers/${id}`);
}

// ── Outstanding vouchers ──────────────────────────────────────────────────────
export interface OutstandingVoucher {
  id: string;
  voucher_type: string;
  voucher_number?: string;
  voucher_date: string;
  party_name?: string;
  narration?: string;
  amount: number;
  currency: string;
  is_settled: boolean;
  settled_ref?: string;
  settled_date?: string;
}

export function getOutstanding(clientId: string): Promise<OutstandingVoucher[]> {
  return api.get<OutstandingVoucher[]>(`/api/v1/vouchers/outstanding/${clientId}`);
}

export function settleVoucher(id: string, payload: { settled_ref: string; settled_date?: string }) {
  return api.post<OutstandingVoucher>(`/api/v1/vouchers/${id}/settle`, payload);
}

// ── Connector Key (Tally Windows agent auth) ──────────────────────────────────
export interface ConnectorKeyResponse {
  connector_api_key: string | null;
  tenant_id: string;
}

export function getConnectorKey() {
  return api.get<ConnectorKeyResponse>("/api/v1/connector/key");
}

export function regenerateConnectorKey() {
  return api.post<ConnectorKeyResponse>("/api/v1/connector/key/regenerate", {});
}// rebuild Fri Nov 13 00:17:13 UTC 2026

// ── Periods ───────────────────────────────────────────────────────────────────
export interface PeriodChecklistItem {
  id: string;
  step_number: number;
  item_key: string;
  phase: string;
  title: string;
  description?: string;
  status: "PENDING" | "IN_PROGRESS" | "COMPLETE" | "NOT_APPLICABLE";
  completed_by?: string;
  completed_at?: string;
  notes?: string;
}

export interface Period {
  id: string;
  client_id: string;
  period_start: string;
  period_end: string;
  label?: string;
  is_vat_period: boolean;
  status: "OPEN" | "CLOSED" | "FILED";
  assigned_to?: string;
  closed_at?: string;
  filed_at?: string;
  checklist: PeriodChecklistItem[];
}

export interface CreatePeriodPayload {
  client_id: string;
  period_start: string;
  period_end: string;
  label?: string;
  is_vat_period?: boolean;
  vat_quarter_end?: string;
  assigned_to?: string;
}

export function getPeriods(clientId: string) {
  return api.get<Period[]>(`/api/v1/periods/?client_id=${clientId}`);
}

export function createPeriod(payload: CreatePeriodPayload) {
  return api.post<Period>("/api/v1/periods/", payload);
}

export function markPeriodAsVat(periodId: string) {
  return api.patch<Period>(`/api/v1/periods/${periodId}/vat-period`, {});
}

export function tickChecklistItem(
  periodId: string,
  itemKey: string,
  status: string,
  notes?: string
) {
  return api.patch<PeriodChecklistItem>(
    `/api/v1/periods/${periodId}/checklist/${itemKey}`,
    { status, notes }
  );
}

export interface VATBoxes {
  box1: { amount: number; vat: number };
  box2: { amount: number; vat: number };
  box3: { amount: number; vat: number };
  box4: { amount: number };
  box5: { amount: number };
  box6: { amount: number; vat: number };
  box7: { amount: number; vat: number };
  box8_total_output_vat: number;
  box9: { amount: number; vat: number };
  box10: { amount: number; vat: number };
  box11: { amount: number; vat: number };
  box12: { amount: number; vat: number };
  box13_total_input_vat: number;
  box14_net_vat_due: number;
}
export interface VATReturn {
  id: string;
  period_id: string;
  status: string;
  boxes: VATBoxes;
  emaratax_ref?: string;
  submitted_at?: string;
  approved_at?: string;
}

export function getVatReturn(periodId: string) {
  return api.get<VATReturn>(`/api/v1/periods/${periodId}/vat`);
}
export function updateVatReturn(periodId: string, payload: Record<string, number>) {
  return api.patch<VATReturn>(`/api/v1/periods/${periodId}/vat`, payload);
}

// ── Manual voucher types ──────────────────────────────────────────────────────
export interface ManualVoucherRequest {
  voucher_type: string
  voucher_number: string
  voucher_date: string
  narration?: string
  line_items: { ledger: string; type: string; amount: number; is_party?: boolean }[]
  bill_ref?: string
  bill_party?: string
  template_name?: string
}

export function createManualVoucher(clientId: string, data: ManualVoucherRequest) {
  return api.post(`/api/v1/vouchers/manual/${clientId}`, data);
}

export function listVoucherTemplates(clientId: string) {
  return api.get(`/api/v1/vouchers/templates/${clientId}`);
}

export function createFromTemplate(templateId: string, newDate: string, newRef?: string) {
  const params = new URLSearchParams({ new_date: newDate, ...(newRef ? { new_ref: newRef } : {}) });
  return api.post(`/api/v1/vouchers/from-template/${templateId}?${params}`, {});
}

export interface LedgerPushResult {
  pushed: number;
  created: number;
  already_exists: number;
  errors: { ledger: string; error: string }[];
  created_names: string[];
  message: string;
}

export function pushLedgersToTally(clientId: string): Promise<LedgerPushResult> {
  return api.post<LedgerPushResult>(`/api/v1/tally/push-ledgers/${clientId}`, {});
}
