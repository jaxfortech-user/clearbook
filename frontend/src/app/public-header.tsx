import Link from "next/link";
import { ArrowUpRight, BookOpen } from "lucide-react";
import styles from "./public.module.css";

export function PublicHeader({ product = false }: { product?: boolean }) {
  return (
    <header className={styles.header}>
      <Link href="/" className={styles.brand}>
        <span className="brand-mark"><BookOpen size={21} aria-hidden /></span>
        <span>Jaxfor Finance<small>Financial Intelligence Platform</small></span>
      </Link>
      {product ? (
        <nav>
          <a href="#features">Features</a>
          <a href="#pricing">Pricing</a>
          <Link href="/login">Sign in <ArrowUpRight size={16} /></Link>
        </nav>
      ) : (
        <Link className={styles.explore} href="/products/jaxfor-finance" target="_blank" rel="noopener noreferrer">
          <span>Explore <span className={styles.long}>Jaxfor Finance</span><span className={styles.short}>product</span></span>
          <ArrowUpRight size={17} aria-hidden /><span className="sr-only"> (opens in a new tab)</span>
        </Link>
      )}
    </header>
  );
}
