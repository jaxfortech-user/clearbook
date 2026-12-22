"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { BookOpen, Briefcase, Building2, CheckCircle, LogOut, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { createTenant, getTenants, updateTenant, type CreateTenantPayload, type TenantSummary } from "@/lib/api";
import { clearToken, getAuthUser } from "@/lib/auth";
import styles from "./tenants.module.css";

const PLANS = ["trial", "professional", "enterprise"];
const emptyForm: CreateTenantPayload = {
  name: "", contact_email: "", contact_phone: "", plan: "trial",
  admin_email: "", admin_password: "", admin_full_name: "",
};

export default function TenantsPage() {
  const router = useRouter();
  const dialog = useRef<HTMLDialogElement>(null);
  const [tenants, setTenants] = useState<TenantSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [updating, setUpdating] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [form, setForm] = useState<CreateTenantPayload>(emptyForm);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setTenants(await getTenants());
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not load CA firms.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (getAuthUser()?.role !== "super_admin") {
      router.replace("/dashboard");
      return;
    }
    const controller = new AbortController();
    getTenants().then(rows => {
      if (!controller.signal.aborted) setTenants(rows);
    }).catch(e => {
      if (!controller.signal.aborted) setError(e.message);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [router]);

  async function handleCreate(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    setFormError(null);
    setSuccess(null);
    try {
      const result = await createTenant(form);
      setForm(emptyForm);
      dialog.current?.close();
      setSuccess(result.message);
      await load();
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "Could not create the firm.");
    } finally {
      setSaving(false);
    }
  }

  async function toggleActive(tenant: TenantSummary) {
    setUpdating(tenant.id);
    setError(null);
    setSuccess(null);
    try {
      await updateTenant(tenant.id, { is_active: !tenant.is_active });
      await load();
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not update the firm status.");
    } finally {
      setUpdating(null);
    }
  }

  function openForm() {
    setFormError(null);
    dialog.current?.showModal();
  }

  function handleLogout() {
    clearToken();
    router.push("/login");
  }

  const summary = [
    { label: "Total firms", value: tenants.length, icon: Building2 },
    { label: "Active firms", value: tenants.filter(tenant => tenant.is_active).length, icon: CheckCircle },
    { label: "Total clients", value: tenants.reduce((total, tenant) => total + tenant.client_count, 0), icon: Briefcase },
  ];

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.headerInner}>
          <div className={styles.brand}>
            <span className="brand-mark"><BookOpen size={21} aria-hidden /></span>
            <div><strong>Jaxfor Finance</strong><span>Super Admin</span></div>
          </div>
          <button className={styles.signOut} type="button" onClick={handleLogout}>
            <LogOut size={16} aria-hidden /> Sign out
          </button>
        </div>
      </header>

      <main className={styles.content}>
        <div className={styles.heading}>
          <div>
            <h1>CA Firms</h1>
            <a href="/admin/subscriptions" style={{color:"inherit",textDecoration:"underline"}}>Trial and subscription controls</a>
            <p>Manage firms, plans, and access to Jaxfor Finance.</p>
          </div>
          <Button type="button" onClick={openForm}><Plus aria-hidden /> Add CA firm</Button>
        </div>

        {success && <p className={styles.success} role="status">{success}</p>}
        {error && <p className={styles.error} role="alert">{error}</p>}

        <dl className={styles.summary} aria-label="Firm overview" aria-busy={loading}>
          {summary.map(({ label, value, icon: Icon }) => (
            <div key={label} className={styles.metric}>
              <span className={styles.metricIcon}><Icon size={19} aria-hidden /></span>
              <dt>{label}</dt>
              <dd>{loading || (error && !tenants.length) ? "—" : value}</dd>
            </div>
          ))}
        </dl>

        <section className={styles.directory} aria-labelledby="firm-directory">
          <h2 id="firm-directory">Firm directory</h2>
          <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="firm-directory">
            <table className={styles.table} aria-labelledby="firm-directory" aria-busy={loading}>
              <thead>
                <tr>{["Firm", "Contact", "Plan", "Users", "Clients", "Status"].map(label => (
                  <th key={label} scope="col">{label}</th>
                ))}</tr>
              </thead>
              <tbody>
                {loading && !tenants.length && <tr><td className={styles.empty} colSpan={6}><span role="status">Loading firms…</span></td></tr>}
                {!loading && !error && !tenants.length && <tr><td className={styles.empty} colSpan={6}>No firms yet. Add a CA firm to get started.</td></tr>}
                {!loading && error && !tenants.length && (
                  <tr><td className={styles.empty} colSpan={6}>
                    <Button type="button" variant="secondary" onClick={() => void load()}>Retry loading firms</Button>
                  </td></tr>
                )}
                {tenants.map(tenant => (
                  <tr key={tenant.id}>
                    <th scope="row"><strong>{tenant.name}</strong><small>{tenant.slug}</small></th>
                    <td>{tenant.contact_email || "—"}</td>
                    <td><span className={styles.plan} data-plan={tenant.plan}>{tenant.plan}</span></td>
                    <td>{tenant.user_count}</td>
                    <td>{tenant.client_count}</td>
                    <td>
                      <span className={styles.status} data-active={tenant.is_active}>{tenant.is_active ? "Active" : "Inactive"}</span>
                      {tenant.managed ? <a href="/admin/subscriptions">Manage subscription</a> : <button type="button" className={styles.statusAction} disabled={updating !== null}
                        aria-label={`${tenant.is_active ? "Deactivate" : "Activate"} ${tenant.name}`}
                        onClick={() => void toggleActive(tenant)}>
                        {updating === tenant.id ? "Updating…" : tenant.is_active ? "Deactivate" : "Activate"}
                      </button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </main>

      <dialog ref={dialog} className={styles.dialog} aria-labelledby="add-firm-title"
        onCancel={event => { if (saving) event.preventDefault(); }}
        onClick={event => { if (!saving && event.target === event.currentTarget) dialog.current?.close(); }}>
        <form className={styles.form} onSubmit={handleCreate} aria-busy={saving}>
          <h2 id="add-firm-title">Add CA firm</h2>
          <fieldset disabled={saving}>
            <label>Firm name <input required value={form.name}
              onChange={event => setForm({ ...form, name: event.target.value })} /></label>
            <div className={styles.formRow}>
              <label>Contact email <input type="email" value={form.contact_email}
                onChange={event => setForm({ ...form, contact_email: event.target.value })} /></label>
              <label>Plan <select value={form.plan} onChange={event => setForm({ ...form, plan: event.target.value })}>
                {PLANS.map(plan => <option key={plan} value={plan}>{plan[0].toUpperCase() + plan.slice(1)}</option>)}
              </select></label>
            </div>
          </fieldset>
          <fieldset disabled={saving}>
            <legend>CA admin account</legend>
            <label>Full name <input value={form.admin_full_name}
              onChange={event => setForm({ ...form, admin_full_name: event.target.value })} /></label>
            <label>Admin email <input type="email" required value={form.admin_email}
              onChange={event => setForm({ ...form, admin_email: event.target.value })} /></label>
            <label>Password <input type="password" autoComplete="new-password" minLength={8} required
              value={form.admin_password} onChange={event => setForm({ ...form, admin_password: event.target.value })} /></label>
          </fieldset>
          {formError && <p className={styles.error} role="alert">{formError}</p>}
          <div className={styles.formActions}>
            <Button type="button" variant="secondary" disabled={saving} onClick={() => dialog.current?.close()}>Cancel</Button>
            <Button type="submit" disabled={saving}>{saving ? "Creating…" : "Create firm"}</Button>
          </div>
        </form>
      </dialog>
    </div>
  );
}
