import type { Metadata } from "next";
import type { ReactNode } from "react";
import { ArrowUp, Mail } from "lucide-react";
import { contact, operator, policies, policyVersion, type PolicyPath } from "@/lib/policies";
import { PublicHeader } from "./public-header";
import { PolicyLinks } from "./policy-links";
import s from "./policies.module.css";

export function policyMetadata(path: PolicyPath, description: string): Metadata {
  return {
    title: policies[path] + " | Jaxfor Finance",
    description,
    robots: { index: false, follow: true },
  };
}

export function Contact({subject}: {subject: string}) {
  return <a href={"mailto:"+contact+"?subject="+encodeURIComponent("Jaxfor Finance — "+subject)}>{contact}</a>;
}

export function PolicyDocument({path, summary, sections}: {
  path: PolicyPath;
  summary: string;
  sections: readonly (readonly [string, string, ReactNode])[];
}) {
  const title = policies[path];
  return <div id="top" className={s.page}>
    <a href="#document" className={s.skip}>Skip to document</a>
    <PublicHeader />
    <PolicyLinks current={path} />
    <main id="document">
      <header className={s.intro}>
        <div className={s.label}>India &amp; United Arab Emirates</div>
        <h1>{title}</h1>
        <p>{summary}</p>
        <div className={s.meta}><strong>Draft for review</strong> Version {policyVersion} · {operator}</div>
      </header>
      <div className={s.body}>
        <aside>
          <nav aria-label="On this page">
            <h2>On this page</h2>
            <ol>{sections.map(([id,name])=><li key={id}><a href={"#"+id}>{name}</a></li>)}</ol>
          </nav>
          <div className={s.help}><Mail size={18} aria-hidden/> <Contact subject={title}/></div>
        </aside>
        <article aria-label={title}>
          {sections.map(([id,name,body],i)=><section key={id} aria-labelledby={id}>
            <h2 id={id} tabIndex={-1}><span aria-hidden>{String(i+1).padStart(2,"0")}</span>{name}</h2>
            {body}
          </section>)}
          <a className={s.up} href="#top">Back to top <ArrowUp size={16} aria-hidden/></a>
        </article>
      </div>
    </main>
    <footer><PolicyLinks current={path}/></footer>
  </div>;
}
