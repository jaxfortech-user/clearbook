"use client";

import { useState } from "react";
import { MessageSquare, X } from "lucide-react";
import { AssistantChat } from "@/components/chat/AssistantChat";

export function FloatingChat() {
  const [open, setOpen] = useState(false);
  return <>
    {open && <div style={{ position: "fixed", right: 20, bottom: 84, zIndex: 1000, width: "min(460px, calc(100vw - 24px))", height: "min(700px, calc(100dvh - 105px))", background: "#fff", border: "1px solid #e6e8ee", borderRadius: 15, boxShadow: "0 12px 40px rgba(20,25,50,.18)", overflow: "hidden" }}>
      <AssistantChat compact onClose={() => setOpen(false)} />
    </div>}
    <button type="button" aria-label={open ? "Close Jaxfor Finance Assistant" : "Open Jaxfor Finance Assistant"} onClick={() => setOpen((value) => !value)} style={{ position: "fixed", right: 24, bottom: 24, width: 54, height: 54, border: 0, borderRadius: "50%", background: "#2f52c4", color: "#fff", boxShadow: "0 4px 16px rgba(82,102,235,.4)", display: "grid", placeItems: "center", cursor: "pointer", zIndex: 1001 }}>
      {open ? <X size={22} /> : <MessageSquare size={22} />}
    </button>
  </>;
}
