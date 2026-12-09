"use client";

import { Dialog } from "@base-ui/react/dialog";
import { Command, LogOut, Menu, ShieldAlert, UserCog } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { Skeleton } from "@/components/kit";
import { ThemeToggle } from "@/components/shell/theme-toggle";
import { ROLE_LABEL, canOpen, itemFor, sectionsFor } from "@/lib/admin/nav";
import { adminSignOut, ensureAdminSession, useAdminSession } from "@/lib/admin/session";
import { cn } from "@/lib/utils";

import { AdminSearch } from "./admin-search";
import { CommandPalette } from "./command-palette";
import { SetupBanner } from "./setup-banner";
import { StepUpModal } from "./step-up-modal";

function AdminSidebar({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  const role = useAdminSession((s) => s.admin?.role);
  const current = itemFor(pathname);
  if (!role) return null;
  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto px-2 py-4">
      <Link href="/admin" className="flex items-center gap-2 px-2" onClick={onNavigate}>
        <span className="font-display text-base font-semibold">Agentic Bay</span>
        <span className="rounded bg-primary px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-primary-foreground uppercase">
          Admin
        </span>
      </Link>
      <nav aria-label="Admin" className="space-y-3">
        {sectionsFor(role).map((section) => (
          <div key={section.title}>
            <p className="px-2 pb-1 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
              {section.title}
            </p>
            {section.items.map(({ href, label, icon: Icon }) => {
              const active = current?.href === href;
              return (
                <Link
                  key={href}
                  href={href}
                  onClick={onNavigate}
                  aria-current={active ? "page" : undefined}
                  className={cn(
                    "flex items-center gap-2 rounded-md px-2 py-1.5 text-muted-foreground hover:bg-muted hover:text-foreground",
                    active &&
                      "bg-primary/10 font-medium text-primary hover:bg-primary/10 hover:text-primary"
                  )}
                >
                  <Icon className="size-4" />
                  {label}
                </Link>
              );
            })}
          </div>
        ))}
      </nav>
    </div>
  );
}

/** The console frame: auth guard, role navigation, search, ⌘K and the step-up modal. */
export function AdminShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const status = useAdminSession((s) => s.status);
  const admin = useAdminSession((s) => s.admin);
  const [drawer, setDrawer] = useState(false);
  const [palette, setPalette] = useState(false);

  useEffect(() => {
    void ensureAdminSession();
  }, []);

  useEffect(() => {
    if (status === "anonymous") {
      router.replace(`/admin/login?next=${encodeURIComponent(pathname)}`);
    }
  }, [status, pathname, router]);

  const allowed = admin ? canOpen(admin.role, pathname) : true;

  return (
    <div className="admin-console min-h-screen bg-background">
      <aside className="fixed inset-y-0 left-0 hidden w-56 border-r bg-sidebar lg:block">
        <AdminSidebar />
      </aside>
      <Dialog.Root open={drawer} onOpenChange={setDrawer}>
        <Dialog.Portal>
          <Dialog.Backdrop className="fixed inset-0 z-50 bg-black/40 lg:hidden" />
          <Dialog.Popup
            aria-label="Navigation"
            className="admin-console fixed inset-y-0 left-0 z-50 w-64 border-r bg-sidebar shadow-xl lg:hidden"
          >
            <AdminSidebar onNavigate={() => setDrawer(false)} />
          </Dialog.Popup>
        </Dialog.Portal>
      </Dialog.Root>
      <div className="lg:pl-56">
        <header className="sticky top-0 z-30 flex h-12 items-center gap-2 border-b bg-background/90 px-3 backdrop-blur-md sm:px-4">
          <button
            type="button"
            aria-label="Open navigation"
            onClick={() => setDrawer(true)}
            className="inline-flex size-8 items-center justify-center rounded-md hover:bg-muted lg:hidden"
          >
            <Menu className="size-4" />
          </button>
          {status === "authenticated" ? <AdminSearch /> : null}
          <div className="ml-auto flex items-center gap-1">
            <button
              type="button"
              onClick={() => setPalette(true)}
              className="hidden items-center gap-1.5 rounded-md border px-2 py-1 text-xs text-muted-foreground hover:bg-muted sm:inline-flex"
            >
              <Command className="size-3.5" /> K
              <span className="sr-only">Open the command palette</span>
            </button>
            <ThemeToggle />
            {admin ? (
              <>
                <Link
                  href="/admin/account"
                  className="hidden items-center gap-1.5 rounded-md px-2 py-1 hover:bg-muted md:inline-flex"
                >
                  <UserCog className="size-4 text-muted-foreground" />
                  <span className="max-w-40 truncate">{admin.email}</span>
                  <span className="rounded border px-1 text-[10px] font-semibold text-muted-foreground uppercase">
                    {ROLE_LABEL[admin.role]}
                  </span>
                </Link>
                <button
                  type="button"
                  aria-label="Sign out"
                  onClick={async () => {
                    await adminSignOut();
                    router.replace("/admin/login");
                  }}
                  className="inline-flex size-8 items-center justify-center rounded-md hover:bg-muted"
                >
                  <LogOut className="size-4" />
                </button>
              </>
            ) : null}
          </div>
        </header>
        <main className="mx-auto w-full max-w-7xl px-3 py-5 sm:px-5">
          {status !== "authenticated" || !admin ? (
            <div className="space-y-3" aria-busy="true">
              <Skeleton className="h-7 w-48" />
              <Skeleton className="h-40" />
            </div>
          ) : allowed ? (
            <>
              <SetupBanner />
              <Suspense fallback={<Skeleton className="h-40" />}>{children}</Suspense>
            </>
          ) : (
            <NotForRole />
          )}
        </main>
      </div>
      {status === "authenticated" ? (
        <>
          <CommandPalette open={palette} onOpenChange={setPalette} />
          <StepUpModal />
        </>
      ) : null}
    </div>
  );
}

function NotForRole() {
  const role = useAdminSession((s) => s.admin?.role);
  return (
    <div className="mx-auto mt-16 max-w-md space-y-2 text-center" data-testid="not-for-role">
      <ShieldAlert className="mx-auto size-8 text-status-warning" />
      <h1 className="font-display text-xl font-semibold">Not for your role</h1>
      <p className="text-muted-foreground">
        {role ? ROLE_LABEL[role] : "Your"} admins can&apos;t use this page. Ask a superadmin if you
        need it.
      </p>
      <Link href="/admin" className="text-primary hover:underline">
        Back to the overview
      </Link>
    </div>
  );
}
