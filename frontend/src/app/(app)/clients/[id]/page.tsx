export const instant = false;

import { WorkspaceLoading } from "@/components/layout/topbar";
import { Suspense } from "react";
import ClientDetailPage from "./client-page";

export default async function Page() {
  return (
    <Suspense fallback={<WorkspaceLoading title="Client Detail" />}>
      <ClientDetailPage />
    </Suspense>
  );
}
