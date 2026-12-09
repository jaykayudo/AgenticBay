import {
  ArrowLeftRight,
  BadgeCheck,
  Banknote,
  Boxes,
  ClipboardCheck,
  Cog,
  FileClock,
  Inbox,
  Landmark,
  LayoutDashboard,
  type LucideIcon,
  MessagesSquare,
  Network,
  Receipt,
  RotateCcw,
  Scale,
  ScrollText,
  ShieldCheck,
  Stamp,
  Tags,
  Undo2,
  Users,
  Wallet,
  Workflow,
} from "lucide-react";

import type { AdminRole } from "./types";

/** The console's sections and what each role may see and do (D-60). The backend
 * refuses anything else anyway; this keeps the UI from offering it. */

const ALL: readonly AdminRole[] = ["SUPERADMIN", "OPS", "FINANCE"];
const OPS: readonly AdminRole[] = ["SUPERADMIN", "OPS"];
const MONEY: readonly AdminRole[] = ["SUPERADMIN", "FINANCE"];
const SUPER: readonly AdminRole[] = ["SUPERADMIN"];

export type NavItem = {
  href: string;
  label: string;
  icon: LucideIcon;
  roles: readonly AdminRole[];
};
export type NavSection = { title: string; items: NavItem[] };

export const SECTIONS: NavSection[] = [
  {
    title: "Home",
    items: [{ href: "/admin", label: "Overview", icon: LayoutDashboard, roles: ALL }],
  },
  {
    title: "Review",
    items: [
      { href: "/admin/review", label: "Agents to review", icon: ClipboardCheck, roles: ALL },
      { href: "/admin/tier-reviews", label: "Tier reviews", icon: BadgeCheck, roles: ALL },
      { href: "/admin/agents", label: "Agents", icon: Boxes, roles: ALL },
    ],
  },
  {
    title: "Support",
    items: [
      { href: "/admin/disputes", label: "Disputes", icon: Scale, roles: ALL },
      { href: "/admin/users", label: "Users", icon: Users, roles: ALL },
      { href: "/admin/sessions", label: "Sessions", icon: MessagesSquare, roles: ALL },
      { href: "/admin/jobs", label: "Jobs", icon: Workflow, roles: ALL },
      { href: "/admin/invoices", label: "Invoices", icon: Receipt, roles: ALL },
    ],
  },
  {
    title: "Money",
    items: [
      { href: "/admin/money/deposits", label: "Deposits", icon: Inbox, roles: MONEY },
      { href: "/admin/money/transfers", label: "Transfers", icon: ArrowLeftRight, roles: MONEY },
      { href: "/admin/money/refunds", label: "Refunds", icon: Undo2, roles: MONEY },
      { href: "/admin/money/approvals", label: "Approvals", icon: Stamp, roles: MONEY },
      { href: "/admin/money/fees", label: "Treasury and fees", icon: Landmark, roles: MONEY },
      { href: "/admin/money/network-fees", label: "Network fees", icon: Banknote, roles: MONEY },
      { href: "/admin/money/wallets", label: "Wallets", icon: Wallet, roles: MONEY },
    ],
  },
  {
    title: "Platform",
    items: [
      { href: "/admin/platform/settings", label: "Settings", icon: Cog, roles: ALL },
      { href: "/admin/platform/categories", label: "Categories", icon: Tags, roles: ALL },
      { href: "/admin/platform/indexers", label: "Indexers", icon: Network, roles: ALL },
      { href: "/admin/platform/outbox", label: "Outbox", icon: RotateCcw, roles: ALL },
      { href: "/admin/platform/tasks", label: "Tasks", icon: FileClock, roles: ALL },
      { href: "/admin/platform/audit", label: "Audit log", icon: ScrollText, roles: ALL },
    ],
  },
  {
    title: "Admins",
    items: [{ href: "/admin/admins", label: "Accounts", icon: ShieldCheck, roles: SUPER }],
  },
];

/** Pages outside the navigation, and who may open them. */
const EXTRA: { href: string; roles: readonly AdminRole[] }[] = [
  { href: "/admin/account", roles: ALL },
];

/** The sections a role sees, without the items it can't use (empty sections dropped). */
export function sectionsFor(role: AdminRole): NavSection[] {
  return SECTIONS.map((section) => ({
    ...section,
    items: section.items.filter((item) => item.roles.includes(role)),
  })).filter((section) => section.items.length > 0);
}

/** The nav item a path belongs to (the longest matching prefix). */
export function itemFor(pathname: string): NavItem | null {
  let best: NavItem | null = null;
  for (const item of SECTIONS.flatMap((s) => s.items)) {
    const match =
      pathname === item.href || (item.href !== "/admin" && pathname.startsWith(`${item.href}/`));
    if (match && (!best || item.href.length > best.href.length)) best = item;
  }
  return best;
}

/** Whether a role may open a page (unknown admin pages: yes; the API decides). */
export function canOpen(role: AdminRole, pathname: string): boolean {
  const extra = EXTRA.find((e) => pathname === e.href || pathname.startsWith(`${e.href}/`));
  if (extra) return extra.roles.includes(role);
  const item = itemFor(pathname);
  return item ? item.roles.includes(role) : true;
}

/** Actions and the roles that may take them (mirrors the backend's role matrix). */
export const ACTIONS = {
  "agent.review": OPS,
  "agent.suspend": OPS,
  "agent.tier": MONEY,
  "tier.decide": MONEY,
  "dispute.note": ALL,
  "dispute.review": MONEY,
  "dispute.resolve": MONEY,
  "session.close": OPS,
  "user.status": OPS,
  "user.message": OPS,
  "user.signin": OPS,
  "outbox.retry": OPS,
  "money.write": MONEY,
  "treasury.write": SUPER,
  "wallets.create": SUPER,
  "admins.write": SUPER,
} as const satisfies Record<string, readonly AdminRole[]>;

export type Action = keyof typeof ACTIONS;

export function can(role: AdminRole | null | undefined, action: Action): boolean {
  return Boolean(role && (ACTIONS[action] as readonly AdminRole[]).includes(role));
}

export const ROLE_LABEL: Record<AdminRole, string> = {
  SUPERADMIN: "Superadmin",
  OPS: "Operations",
  FINANCE: "Finance",
};
