import { getAuthUser } from "./auth";

function key() {
  const user = getAuthUser();
  return user?.user_id ? "jaxfor.company." + JSON.stringify([user.tenant_id, user.user_id]) : null;
}

// Scope to this tab and authenticated workspace. Never accept an inaccessible company.
export function rememberCompany(id: string) {
  try {
    const k = key();
    if (k) {
      if (id) sessionStorage.setItem(k, id);
      else sessionStorage.removeItem(k);
    }
  } catch { /* Storage may be disabled. */ }
  return id;
}

export function chosenCompany(rows: {id:string}[], fallback = "") {
  const requested = new URLSearchParams(window.location.search).get("client_id");
  let saved = "";
  try { const k = key(); if (k) saved = sessionStorage.getItem(k) || ""; } catch {}
  if (requested && rows.some(r => r.id === requested)) return rememberCompany(requested);
  return rows.some(r => r.id === saved) ? saved : fallback;
}
