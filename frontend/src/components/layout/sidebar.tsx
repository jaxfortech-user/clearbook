"use client";

import { useState, useEffect } from "react";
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
  TrendingUp,
  Landmark,
  ClipboardCheck,
  Building2,
  BookMarked,
  Monitor,
  Menu,
  X,
} from "lucide-react";
import { clearToken, getAuthUser } from "@/lib/auth";

const nav = [
  { href: "/dashboard", label: "Overview", icon: LayoutDashboard },
  { href: "/clients", label: "Clients", icon: Users },
  { href: "/documents", label: "Documents", icon: FileText },
  { href: "/review", label: "Accounting review", icon: ClipboardCheck },
  { href: "/vouchers", label: "Vouchers", icon: Receipt },
];

const reportsNav = [
  { href: "/reports/trading-dashboard", label: "Trading Dashboards", icon: LayoutDashboard },
  { href: "/reports/vat", label: "VAT Workings", icon: TrendingUp },
  { href: "/reports/vat201", label: "VAT Form 201", icon: TrendingUp },
  { href: "/reports/ageing", label: "AR/AP Ageing", icon: TrendingUp },
  { href: "/reports/balance-sheet", label: "Balance Sheet", icon: Landmark },
  { href: "/reports/tax-invoice-register", label: "Tax Invoice Register", icon: TrendingUp },
  { href: "/reports/purchase-register", label: "Purchase Register", icon: TrendingUp },
  { href: "/reports/party-ledger", label: "Party Ledger", icon: TrendingUp },
  { href: "/reports/sales-analysis", label: "Sales Analysis", icon: TrendingUp },
  { href: "/reports/voucher-register", label: "Voucher Register", icon: TrendingUp },
  { href: "/reports/cash-flow", label: "Cash Flow", icon: TrendingUp },
  { href: "/reports/expense-analysis", label: "Expense Analysis", icon: TrendingUp },
  { href: "/reports/outstanding", label: "Outstanding Invoices", icon: TrendingUp },
  { href: "/bank-rec", label: "Bank Reconciliation", icon: Landmark },
  { href: "/checklist", label: "Month-end Checklist", icon: ClipboardCheck },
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

const financeLinks = [{ href: "/reports", label: "Financial Reports", icon: Landmark }, ...reportsNav];
const adminLinks = [{ href: "/admin/tenants", label: "Tenants", icon: Building2 }];

export function Sidebar() {
  const pathname = usePathname();
  const router = useRouter();
  const [userOpen, setUserOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [authUser, setAuthUser] = useState<ReturnType<typeof getAuthUser>>(null);
  const inFinance = financeLinks.some(({ href }) => pathname === href || pathname.startsWith(href + "/"));

  useEffect(() => {
    setAuthUser(getAuthUser());
  }, []);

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
          <details className="sidebar-group sidebar-finance" key={String(inFinance)} open={inFinance}>
            <summary className="sidebar-link">
              <Landmark size={17} strokeWidth={1.8} aria-hidden />
              <span>Dashboard</span>
              <ChevronDown className="sidebar-chevron" size={15} aria-hidden />
            </summary>
            <div className="sidebar-nested"><NavLinks items={financeLinks} {...linkProps} /></div>
          </details>
          <div className="sidebar-group">
            <p className="sidebar-label">Settings</p>
            <NavLinks items={settingsNav} {...linkProps} />
          </div>
          {authUser?.role === "super_admin" && (
            <div className="sidebar-group">
              <p className="sidebar-label">Platform admin</p>
              <NavLinks items={adminLinks} {...linkProps} />
            </div>
          )}
        </nav>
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
