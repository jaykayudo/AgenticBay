import {
  BarChart3,
  Bot,
  Briefcase,
  CreditCard,
  FileText,
  LayoutDashboard,
  MessagesSquare,
  Wallet,
  type LucideIcon,
} from "lucide-react";

export type NavLink = { href: string; label: string; icon: LucideIcon };
export type Dashboard = "user" | "owner";

export const USER_LINKS: NavLink[] = [
  { href: "/user-dashboard/sessions", label: "Sessions", icon: MessagesSquare },
  { href: "/user-dashboard/analytics", label: "Analytics", icon: BarChart3 },
  { href: "/user-dashboard/jobs", label: "Jobs", icon: Briefcase },
  { href: "/user-dashboard/payments", label: "Payments", icon: CreditCard },
  { href: "/user-dashboard/wallet", label: "Wallet", icon: Wallet },
];

export const OWNER_LINKS: NavLink[] = [
  { href: "/agent-dashboard", label: "Overview", icon: LayoutDashboard },
  { href: "/agent-dashboard/agents", label: "Agents", icon: Bot },
  { href: "/agent-dashboard/jobs", label: "Jobs", icon: Briefcase },
  { href: "/agent-dashboard/invoices", label: "Invoices", icon: FileText },
];

export const HOME: Record<Dashboard, string> = {
  user: "/user-dashboard/sessions",
  owner: "/agent-dashboard",
};

const LAST_KEY: Record<Dashboard, string> = { user: "ab_last_user", owner: "ab_last_owner" };

/** Which dashboard a path belongs to (profile and settings keep the last one). */
export function dashboardOf(pathname: string, fallback: Dashboard = "user"): Dashboard {
  if (pathname.startsWith("/agent-dashboard")) return "owner";
  if (pathname.startsWith("/user-dashboard")) return "user";
  return fallback;
}

/** Whether a sidebar link is the current page (Overview matches only itself). */
export function isActive(pathname: string, href: string): boolean {
  if (href === "/agent-dashboard") return pathname === href;
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** The ⇄ switch returns to the last page seen in the other dashboard. */
export function rememberPage(pathname: string): void {
  const board = pathname.startsWith("/agent-dashboard")
    ? "owner"
    : pathname.startsWith("/user-dashboard")
      ? "user"
      : null;
  if (!board) return;
  try {
    localStorage.setItem(LAST_KEY[board], pathname);
    localStorage.setItem("ab_last_board", board);
  } catch {
    // storage blocked: the switch goes to the dashboard's home
  }
}

export function lastPage(board: Dashboard): string {
  try {
    return localStorage.getItem(LAST_KEY[board]) ?? HOME[board];
  } catch {
    return HOME[board];
  }
}

export function lastBoard(): Dashboard {
  try {
    return localStorage.getItem("ab_last_board") === "owner" ? "owner" : "user";
  } catch {
    return "user";
  }
}
