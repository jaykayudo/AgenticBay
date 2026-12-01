import { type Action, SECTIONS, can } from "./nav";
import type { AdminRole } from "./types";

/** The ⌘K palette's entries: every page the role can open, and the actions it can
 * take, each opening the screen where the action is done. */
export type Command = { id: string; label: string; group: "Go to" | "Do"; href: string };

const ACTION_COMMANDS: { label: string; href: string; action: Action }[] = [
  { label: "Approve or reject an agent…", href: "/admin/review", action: "agent.review" },
  { label: "Suspend or reactivate an agent…", href: "/admin/agents", action: "agent.suspend" },
  { label: "Decide a tier review…", href: "/admin/tier-reviews", action: "tier.decide" },
  { label: "Resolve a dispute…", href: "/admin/disputes", action: "dispute.resolve" },
  { label: "Attach an orphan deposit…", href: "/admin/money/deposits", action: "money.write" },
  {
    label: "Retry a failed transfer…",
    href: "/admin/money/transfers?status=FAILED",
    action: "money.write",
  },
  { label: "Approve a fee withdrawal…", href: "/admin/money/approvals", action: "money.write" },
  { label: "Request a fee withdrawal…", href: "/admin/money/fees", action: "money.write" },
  { label: "Fund a gas wallet…", href: "/admin/money/fees", action: "money.write" },
  { label: "Change a network fee…", href: "/admin/money/network-fees", action: "money.write" },
  { label: "Unlock a user's sign-in…", href: "/admin/users", action: "user.signin" },
  { label: "Suspend a user…", href: "/admin/users", action: "user.status" },
  { label: "Message a user…", href: "/admin/users", action: "user.message" },
  { label: "Close a session…", href: "/admin/sessions", action: "session.close" },
  { label: "Retry a failed outbox event…", href: "/admin/platform/outbox", action: "outbox.retry" },
  { label: "Add a treasury address…", href: "/admin/money/fees", action: "treasury.write" },
  { label: "Create an admin…", href: "/admin/admins?create=1", action: "admins.write" },
];

export function commandsFor(role: AdminRole): Command[] {
  const pages: Command[] = SECTIONS.flatMap((section) =>
    section.items
      .filter((item) => item.roles.includes(role))
      .map((item) => ({
        id: `go:${item.href}`,
        label: section.title === item.label ? item.label : `${section.title} · ${item.label}`,
        group: "Go to" as const,
        href: item.href,
      }))
  );
  const actions: Command[] = ACTION_COMMANDS.filter((c) => can(role, c.action)).map((c) => ({
    id: `do:${c.label}`,
    label: c.label,
    group: "Do" as const,
    href: c.href,
  }));
  return [...actions, ...pages];
}

/** Commands whose label contains every word of the query (case-insensitive). */
export function filterCommands(commands: Command[], query: string): Command[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return commands;
  return commands.filter((c) => words.every((w) => c.label.toLowerCase().includes(w)));
}
