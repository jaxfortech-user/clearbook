"use client";

import { useState, Suspense } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowRight, Eye, EyeOff, Mail, LockKeyhole, ShieldCheck } from "lucide-react";
import Image from "next/image";
import Link from "next/link";
import skyline from "../skyline.png";
import { PolicyLinks } from "@/app/policy-links";
import { PublicHeader, trials } from "../public-header";
import styles from "../public.module.css";
import { Button } from "@/components/ui/button";
import { GoogleIdentity } from "@/components/google-identity";
import { api, type LoginResponse, login } from "@/lib/api";
import { setToken, setAuthUser } from "@/lib/auth";

function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const destination = searchParams.get("next") ?? "";
  const next = /^\/(?![\/\\])/.test(destination) ? destination : "/dashboard";

  const [signup, setSignup] = useState(searchParams.get("mode") === "signup");
  const [admin, setAdmin] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (signup) {
      const body = `Hello,\n\nPlease arrange Jaxfor Finance access for my work email ${email}.\n\nThank you.`;
      window.location.href = `mailto:${encodeURIComponent(admin)}?subject=Jaxfor%20Finance%20access&body=${encodeURIComponent(body)}`;
      return;
    }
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

  function switchMode(value: boolean) {
    if (signup === value) return;
    setSignup(value);
    setError("");
    setPassword("");
    setShowPassword(false);
  }

  return (
    <div className={styles.shell}>
      <PublicHeader />
      <main className={styles.hero}>
        <Image src={skyline} alt="" fill priority sizes="100vw" className={styles.scene} />
        <div className={styles.intro}>
          <h1>Your financial<br /><span>workspace.</span></h1>
          <p>One place for accountants and clients to work together.</p>
        </div>
        <section className={styles.card} aria-labelledby="access-title">
          <div className={styles.tabs}>
            <button disabled={loading} aria-pressed={!signup} onClick={() => switchMode(false)}>Sign in</button>
            <button disabled={loading} aria-pressed={signup} onClick={() => switchMode(true)}>Request access</button>
          </div>
          <h2 id="access-title">{signup ? "Request access" : "Welcome back"}</h2>
          <p>{signup ? "Your firm administrator manages access. Send them a request from your email app." : "Sign in to your Jaxfor Finance account."}</p>
          {error && <div role="alert">{error}</div>}
          <form onSubmit={handleSubmit} aria-busy={loading}>
            <label htmlFor="email">{signup ? "Your work email" : "Email address"}</label>
            <div className={styles.input}>
              <Mail size={18} aria-hidden />
              <input id="email" type="email" name="email" autoComplete="email" required placeholder="you@company.com"
                value={email} onChange={event => setEmail(event.target.value)} />
            </div>
            {signup ? <>
              <label htmlFor="admin">Firm administrator’s email</label>
              <div className={styles.input}>
                <Mail size={18} aria-hidden />
                <input id="admin" type="email" autoComplete="off" required placeholder="admin@firm.com"
                  value={admin} onChange={event => setAdmin(event.target.value)} />
              </div>
            </> : <>
              <label htmlFor="password">Password</label>
              <div className={styles.input}>
                <LockKeyhole size={18} aria-hidden />
                <input id="password" type={showPassword ? "text" : "password"} name="password" autoComplete="current-password"
                  required placeholder="Enter your password" value={password} onChange={event => setPassword(event.target.value)} />
                <button type="button" aria-label={showPassword ? "Hide password" : "Show password"} onClick={() => setShowPassword(!showPassword)}>
                  {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                </button>
              </div>
            </>}
            <Button type="submit" size="lg" disabled={loading}>
              {signup ? "Open email draft" : loading ? "Signing in…" : "Sign in"} <ArrowRight size={18} />
            </Button>
          </form>
          {!signup && process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID && <div className={styles.googleSignIn}><GoogleIdentity onToken={async token=>{
            setLoading(true);
            try{
              const {access_token,...profile}=await api.post<LoginResponse>("/api/v1/auth/google",{token});
              setToken(access_token); setAuthUser(profile); router.push("/dashboard");
            }catch(e){setError(e instanceof Error ? e.message : "Sign-in failed")}
            finally{setLoading(false)}
          }}/></div>}
          {(signup || !trials) && <div className={styles.note}><ShieldCheck size={16} aria-hidden /> {signup ? "Access requires approval from your firm" : "Secure access for accountants and clients"}</div>}
          {trials && <div className={styles.trialInvite}>
            <span>Setting up a firm?</span>
            <Link href="/signup">Start a 7-day free trial <ArrowRight size={15} aria-hidden /></Link>
          </div>}
        </section>
      </main>
    <PolicyLinks />
    </div>
  );
}

export default function LoginPage() {
  return <Suspense fallback={<PublicHeader />}><LoginForm /></Suspense>;
}
