"use client";

import { useState, useEffect, useSyncExternalStore } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  LayoutDashboard,
  Users,
  FileText,
  Receipt,
  BookOpen,
  ChevronDown,
  LogOut,
  TrendingUp, Boxes, Wallet, ShieldCheck, Scale, Settings, Library,
  Landmark,
  ClipboardCheck,
  ListChecks,
  Building2,
  BookMarked,
  Monitor,
  Menu,
  X,
} from "lucide-react";
import { TrialMeter } from "@/components/trial-meter";
import { clearToken, getAuthUser } from "@/lib/auth";

const nav = [
  { href: "/dashboard", label: "Overview", icon: LayoutDashboard },
  { href: "/clients", label: "Clients", icon: Users },
  { href: "/documents", label: "Documents", icon: FileText },
  { href: "/review", label: "Accounting Review", icon: ClipboardCheck },
  { href: "/validation", label: "AI Accuracy & Validation", icon: ListChecks },
  { href: "/vouchers", label: "Vouchers", icon: Receipt },
];

const settingsNav = [
  { href: "/settings/parties", label: "Customers & Suppliers", icon: Users },
  { href: "/settings/ledgers", label: "Ledger Master", icon: BookMarked },
  { href: "/settings/connectors", label: "Tally PCs", icon: Monitor },
];

type NavigationItem = (typeof nav)[number];

function NavLinks({ items, pathname, onNavigate }: {
  items: NavigationItem[];
  pathname: string;
  onNavigate: () => void;
}) {
  return items.map(({ href, label, icon: Icon }) => {
    const active = pathname === href || (href !== "/reports" && pathname.startsWith(href + "/"));
    return (
      <Link key={href} href={href} className="sidebar-link"
        aria-current={active ? (pathname === href ? "page" : "location") : undefined}
        onClick={onNavigate}>
        <Icon size={17} strokeWidth={1.8} aria-hidden />
        <span>{label}</span>
      </Link>
    );
  });
}

const reportGroup = (title: string, icon: NavigationItem["icon"], rows: string[][]) => ({
  title, icon, items: rows.map(([label, path]) => ({ label, icon, href: path.startsWith("/") ? path : "/reports/" + path })),
});

const groups = [
  reportGroup("Business Intelligence", LayoutDashboard, [
    ["Financial Dashboard", "trading-dashboard"], ["Sales Dashboard", "sales-dashboard"], ["Purchase Dashboard", "purchase-dashboard"],
  ]),
  reportGroup("Financial Statements", Landmark, [
    ["Balance Sheet", "balance-sheet"], ["Profit & Loss", "profit-loss"], ["Trial Balance", "trial-balance"], ["Cash Flow", "cash-flow"],
  ]),
  reportGroup("Accounting Registers", Library, [
    ["Day Book", "day-book"], ["Sales Register", "tax-invoice-register"], ["Purchase Register", "purchase-register"],
    ["Voucher Register", "voucher-register"], ["Party Ledger", "party-ledger"],
  ]),
  reportGroup("Receivables & Payables", Wallet, [
    ["Receivables Ageing", "receivables-ageing"], ["Payables Ageing", "payables-ageing"], ["Outstanding Invoices", "outstanding"],
  ]),
  reportGroup("Inventory", Boxes, [
    ["Stock Summary", "stock-summary"], ["Stock Movement", "stock-movement"], ["Stock Valuation", "stock-valuation"], ["Inventory Analysis", "inventory-analysis"],
  ]),
  reportGroup("Tax & Compliance", Scale, [
    ["VAT Dashboard", "vat-dashboard"], ["VAT Computation", "vat"], ["VAT 201", "vat201"], ["VAT Reconciliation", "vat-reconciliation"],
  ]),
  reportGroup("Banking", TrendingUp, [
    ["Bank Reconciliation", "/bank-rec"], ["Bank Statements", "bank-statements"],
  ]),
  reportGroup("Audit & Verification", ShieldCheck, [
    ["Invoice Audit Trail", "invoice-audit"], ["Tally Reconciliation", "tally-reconciliation"],
    ["Accounting Exceptions", "accounting-exceptions"], ["Month-end Checklist", "/checklist"],
  ]),
  { title: "Settings", icon: Settings, items: settingsNav },
];
const adminLinks = [{ href: "/admin/tenants", label: "Tenants", icon: Building2 }];

function onStorageChange(refresh: () => void) {
  window.addEventListener("storage", refresh);
  return () => window.removeEventListener("storage", refresh);
}

export function Sidebar() {
  const pathname = usePathname();
  const router = useRouter();
  const [userOpen, setUserOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const serializedUser = useSyncExternalStore(onStorageChange, () => JSON.stringify(getAuthUser()), () => "null");
  const authUser: ReturnType<typeof getAuthUser> = JSON.parse(serializedUser);

  useEffect(() => {
    if (!mobileOpen && !userOpen) return;
    function close(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      if (mobileOpen) {
        setMobileOpen(false);
        document.getElementById("mobile-navigation-toggle")?.focus();
      }
      if (userOpen) {
        setUserOpen(false);
        if (!mobileOpen) document.getElementById("sidebar-account-toggle")?.focus();
      }
    }
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [mobileOpen, userOpen]);

  function closeNavigation() {
    setMobileOpen(false);
    setUserOpen(false);
  }

  function handleLogout() {
    clearToken();
    closeNavigation();
    router.push("/login");
  }

  const accountName = authUser?.full_name || authUser?.email?.split("@")[0] || "User";
  const linkProps = { pathname, onNavigate: closeNavigation };

  return (
    <>
      <div className="mobile-navigation">
        <button id="mobile-navigation-toggle" type="button"
          aria-label={mobileOpen ? "Close navigation" : "Open navigation"}
          aria-expanded={mobileOpen} aria-controls="app-sidebar"
          onClick={() => mobileOpen ? closeNavigation() : setMobileOpen(true)}>
          {mobileOpen ? <X size={20} /> : <Menu size={20} />}
        </button>
        <span>Jaxfor Finance</span>
      </div>
      {mobileOpen && <button type="button" className="navigation-backdrop" tabIndex={-1}
        aria-label="Close navigation" onClick={closeNavigation} />}
      <aside id="app-sidebar" className="app-sidebar" data-open={mobileOpen}>
        <Link className="sidebar-brand" href="/dashboard" onClick={closeNavigation}>
          <span className="brand-mark"><BookOpen size={21} strokeWidth={2} aria-hidden /></span>
          <span><strong>Jaxfor Finance</strong><small>Financial Intelligence Platform</small></span>
        </Link>
        <nav aria-label="Workspace navigation" className="sidebar-nav">
          <div className="sidebar-group">
            <p className="sidebar-label">Workspace</p>
            <NavLinks items={nav} {...linkProps} />
          </div>
          {groups.map(({ title, icon: Icon, items }) => {
            const current = items.some(item => item.href === pathname);
            return <details className="sidebar-group sidebar-finance" key={title + String(current)} open={current}>
              <summary className="sidebar-link">
                <Icon size={17} strokeWidth={1.8} aria-hidden />
                <span>{title}</span>
                <ChevronDown className="sidebar-chevron" size={15} aria-hidden />
              </summary>
              <div className="sidebar-nested"><NavLinks items={items} {...linkProps} /></div>
            </details>;
          })}
          {authUser?.role === "super_admin" && (
            <div className="sidebar-group">
              <p className="sidebar-label">Platform admin</p>
              <NavLinks items={adminLinks} {...linkProps} />
            </div>
          )}
        </nav>
        {authUser?.tenant_id && <TrialMeter/>}
        <div className="sidebar-account">
          <button id="sidebar-account-toggle" className="sidebar-account-toggle" type="button"
            aria-expanded={userOpen} aria-controls="sidebar-account-actions"
            onClick={() => setUserOpen(open => !open)}>
            <span className="sidebar-avatar" aria-hidden>{accountName.slice(0, 2).toUpperCase()}</span>
            <span className="sidebar-account-text"><strong>{accountName}</strong><small>{authUser?.email}</small></span>
            <ChevronDown className="sidebar-chevron" size={15} aria-hidden />
          </button>
          <div id="sidebar-account-actions" hidden={!userOpen}>
            <button className="sidebar-link sidebar-signout" type="button" onClick={handleLogout}>
              <LogOut size={16} aria-hidden /> Sign out
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
