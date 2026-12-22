"use client";

import Link from "next/link";
import { useState } from "react";
import { ArrowUpRight, BookOpen, Menu, X } from "lucide-react";
import styles from "./public.module.css";
import s from "./landing.module.css";

export const trials = process.env.NEXT_PUBLIC_TRIAL_ENABLED === "true";
export const signup = trials ? "/signup" : "/login?mode=signup";
export const productUrl = "/products/jaxfor-finance";

export function PublicHeader({ marketing = false }: { marketing?: boolean }) {
  const [open, setOpen] = useState(false);
  const product = <Link className={styles.explore} href={productUrl} target="_blank" rel="noopener noreferrer">
    <span>Explore <span className={styles.long}>Jaxfor Finance</span><span className={styles.short}>product</span></span>
    <ArrowUpRight size={16} aria-hidden /><span className="sr-only"> (opens in a new tab)</span>
  </Link>;
  return (
    <header className={marketing ? s.header : styles.header} onKeyDown={e => { if (e.key === "Escape") setOpen(false); }}>
      <Link href="/" className={styles.brand} onClick={() => setOpen(false)}>
        <span className="brand-mark"><BookOpen size={21} aria-hidden /></span>
        <span>Jaxfor Finance<small>Financial Intelligence Platform</small></span>
      </Link>
      {marketing ? <>
        <nav id="navigation" className={s.links} data-open={open} onClick={() => setOpen(false)}>
          {product}
          <Link href={productUrl + "#pricing"}>Pricing</Link>
          <Link href="/#features">Features</Link>
          <Link href="/#demo">Demo</Link>
          <Link href="/#faq">FAQ</Link>
        </nav>
        <div className={s.actions}>
          <Link href="/login">Sign in</Link>
          <Link className={s.primary} href={signup}>{trials ? "Start 7-day free trial" : "Sign up"}</Link>
          <button aria-label="Menu" aria-expanded={open} aria-controls="navigation" onClick={() => setOpen(!open)}>
            {open ? <X /> : <Menu />}
          </button>
        </div>
      </> : product}
    </header>
  );
}
