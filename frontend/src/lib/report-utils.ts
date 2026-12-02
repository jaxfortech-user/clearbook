export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export function fmt(n: number) {
  return n.toLocaleString("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export function authHeaders(): Record<string, string> {
  const token = typeof window !== "undefined"
    ? (localStorage.getItem("access_token") || localStorage.getItem("clearbook_token"))
    : null;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function reportFetch<T>(path: string): Promise<T> {
  const res = await fetch(`${API}${path}`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${await res.text()}`);
  return res.json();
}

export const COLORS = {
  primary: "#5266eb",
  green: "#059669",
  red: "#dc2626",
  amber: "#b45309",
  bg: "#fafafa",
  card: "#ffffff",
  border: "#ebebeb",
  text: "#0a0a0a",
  muted: "#a3a3a3",
  subtle: "#f5f5f5",
};

export const STATUS_PILL: Record<string, { bg: string; color: string }> = {
  approved:        { bg: "#d1fae5", color: "#059669" },
  synced_to_tally: { bg: "#dbeafe", color: "#1d4ed8" },
  pending_approval:{ bg: "#fef3c7", color: "#b45309" },
  draft:           { bg: "#f5f5f5", color: "#737373" },
  rejected:        { bg: "#fee2e2", color: "#dc2626" },
};
