import { Suspense } from "react";
import { Sidebar } from "@/components/layout/sidebar";
import { FloatingChat } from "@/components/chat/FloatingChat";
import { TallyQueueBanner } from "@/components/layout/tally-queue-banner";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="app-shell">
      <a className="skip-to-content" href="#workspace-content">Skip to content</a>
      <Suspense>
        <Sidebar />
      </Suspense>
      <div className="app-content" id="workspace-content" tabIndex={-1}>
        <TallyQueueBanner />
        {children}
      </div>
      <FloatingChat />
    </div>
  );
}
