import Link from "next/link";
import { policies, type PolicyPath } from "@/lib/policies";
import s from "./policies.module.css";

export function PolicyLinks({ current }: { current?: PolicyPath }) {
  return <nav className={s.links} aria-label="Legal and trust">
    {Object.entries(policies).map(([path, name]) =>
      <Link key={path} href={path} aria-current={current === path ? "page" : undefined}>{name}</Link>)}
  </nav>;
}
