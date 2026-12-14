export const instant = false;

import { Suspense } from "react";
import ClientDetailPage from "./client-page";

export default async function Page() {
  return (
    <Suspense fallback={<div style={{ padding: "40px", textAlign: "center", color: "#5a6b89" }}>Loading...</div>}>
      <ClientDetailPage />
    </Suspense>
  );
}
