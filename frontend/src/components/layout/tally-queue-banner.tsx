"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { AlertCircle, Clock } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type QueueClient = { client_id: string; name: string; count: number; oldest_minutes: number; pc_name: string | null; pc_state: string };
type QueueStatus = { count: number; oldest_minutes: number; stale: boolean; clients: QueueClient[] };

function fmt(mins: number): string {
  if (mins < 60) return `${mins} min`;
  return `${Math.floor(mins / 60)} h ${mins % 60} min`;
}

const PC_TEXT: Record<string, string> = {
  online: "PC online",
  tally_closed: "Tally is closed on the PC",
  offline: "PC offline",
  no_pc: "no Tally PC assigned",
};

export function TallyQueueBanner() {
  const [status, setStatus] = useState<QueueStatus | null>(null);

  useEffect(() => {
    let alive = true;
    async function load() {
      const t = typeof window !== "undefined" ? localStorage.getItem("clearbook_token") : null;
      try {
        const res = await fetch(`${API}/api/v1/tally-queue`, {
          headers: t ? { Authorization: `Bearer ${t}` } : undefined,
        });
        if (alive && res.ok) setStatus(await res.json());
      } catch {}
    }
    load();
    const timer = setInterval(load, 60000);
    return () => { alive = false; clearInterval(timer); };
  }, []);

  if (!status || status.count === 0) return null;

  const red = status.stale;
  const bg = red ? "#fef2f2" : "#fffbeb";
  const border = red ? "#fca5a5" : "#fcd34d";
  const fg = red ? "#991b1b" : "#92400e";

  return (
    <div style={{ background: bg, borderBottom: `1px solid ${border}`, padding: "10px 28px", display: "flex", gap: "10px", alignItems: "flex-start", fontSize: "12.5px", color: fg }}>
      {red ? <AlertCircle size={15} style={{ flexShrink: 0, marginTop: 1 }} /> : <Clock size={15} style={{ flexShrink: 0, marginTop: 1 }} />}
      <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: "4px" }}>
        <span style={{ fontWeight: 600 }}>
          {status.count} voucher{status.count > 1 ? "s" : ""} waiting to post to Tally
          {red ? ` — oldest waiting ${fmt(status.oldest_minutes)}` : ""}
        </span>
        <span>
          {status.clients.slice(0, 4).map((c) => (
            <span key={c.client_id} style={{ marginRight: "14px" }}>
              {c.name} ({c.count}) — {c.pc_name ? `${c.pc_name}: ` : ""}{PC_TEXT[c.pc_state] ?? c.pc_state}
            </span>
          ))}
          {status.clients.length > 4 && <span>and {status.clients.length - 4} more</span>}
        </span>
        <span>
          They post automatically once the Tally PC is on and Tally is open.{" "}
          <Link href="/settings/connectors" style={{ color: fg, fontWeight: 600 }}>Check Tally PCs</Link>
        </span>
      </div>
    </div>
  );
}
