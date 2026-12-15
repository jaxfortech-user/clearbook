"use client";

import { useState, Suspense } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { BookOpen } from "lucide-react";
import { Button } from "@/components/ui/button";
import { login } from "@/lib/api";
import { setToken, setAuthUser } from "@/lib/auth";

function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const next = searchParams.get("next") ?? "/dashboard";

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const res = await login(email, password);
      setToken(res.access_token);
      setAuthUser({ user_id: res.user_id, email: res.email, full_name: res.full_name ?? undefined, role: res.role, tenant_id: res.tenant_id });
      router.push(res.role === "super_admin" ? "/admin/tenants" : next);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Invalid credentials");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="login-shell">
      <div className="login-content">
        <div className="login-brand">
          <span className="brand-mark"><BookOpen size={21} aria-hidden /></span>
          <span>Jaxfor Finance<small>Financial Intelligence Platform</small></span>
        </div>
        <section className="login-card" aria-labelledby="sign-in-heading">
          <h1 id="sign-in-heading">Sign in</h1>
          <p>Access Your Financial Practice Workspace.</p>
          {error && <div role="alert">{error}</div>}
          <form onSubmit={handleSubmit} aria-busy={loading}>
            <label>
              Email
              <input type="email" name="email" autoComplete="username" required
                value={email} onChange={event => setEmail(event.target.value)} />
            </label>
            <label>
              Password
              <input type="password" name="password" autoComplete="current-password" required
                value={password} onChange={event => setPassword(event.target.value)} />
            </label>
            <Button type="submit" size="lg" disabled={loading}>
              {loading ? "Signing in…" : "Sign in"}
            </Button>
          </form>
        </section>
      </div>
    </main>
  );
}

export default function LoginPage() {
  return (
    <Suspense>
      <LoginForm />
    </Suspense>
  );
}