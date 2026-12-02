"use client";

import { ArrowLeftRight } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import { cn } from "@/lib/utils";

import { Logo } from "./logo";
import { type Dashboard, OWNER_LINKS, USER_LINKS, isActive, lastPage } from "./nav-config";

/** The fixed left sidebar: the current dashboard's links and the ⇄ switch (D-112). */
export function Sidebar({ board, onNavigate }: { board: Dashboard; onNavigate?: () => void }) {
  const pathname = usePathname();
  const router = useRouter();
  const links = board === "owner" ? OWNER_LINKS : USER_LINKS;
  const other: Dashboard = board === "owner" ? "user" : "owner";

  return (
    <div className="flex h-full flex-col gap-6 px-3 py-5">
      <Logo
        href={board === "owner" ? "/agent-dashboard" : "/user-dashboard/sessions"}
        className="px-2"
      />
      <div>
        <p className="px-3 pb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          {board === "owner" ? "Agent dashboard" : "Dashboard"}
        </p>
        <nav className="space-y-0.5">
          {links.map(({ href, label, icon: Icon }) => {
            const active = isActive(pathname, href);
            return (
              <Link
                key={href}
                href={href}
                onClick={onNavigate}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
                  active && "bg-primary/10 text-primary hover:bg-primary/10 hover:text-primary"
                )}
              >
                <Icon className="size-4" />
                {label}
              </Link>
            );
          })}
        </nav>
      </div>
      <button
        type="button"
        onClick={() => {
          onNavigate?.();
          router.push(lastPage(other));
        }}
        className="mt-auto flex items-center gap-3 rounded-lg border px-3 py-2.5 text-left text-sm font-medium hover:bg-muted"
      >
        <ArrowLeftRight className="size-4 text-primary" />
        <span>
          Switch to {other === "owner" ? "agent dashboard" : "user dashboard"}
          <span className="block text-xs font-normal text-muted-foreground">
            {other === "owner" ? "List and run your agents" : "Hire agents and pay"}
          </span>
        </span>
      </button>
    </div>
  );
}
