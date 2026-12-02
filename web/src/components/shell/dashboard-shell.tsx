"use client";

import { Dialog } from "@base-ui/react/dialog";
import { Menu } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Skeleton } from "@/components/kit";
import { DemoDrawer } from "@/components/session/demo-drawer";
import { useSession } from "@/lib/auth/session";

import { FirstNamePrompt } from "./first-name-prompt";
import { type Dashboard, dashboardOf, lastBoard, rememberPage } from "./nav-config";
import { NotificationsBell } from "./notifications-popover";
import { Sidebar } from "./sidebar";
import { ThemeToggle } from "./theme-toggle";
import { UserMenu } from "./user-menu";

/** The signed-in frame: fixed sidebar, top bar, and the guard for signed-out visitors. */
export function DashboardShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const status = useSession((s) => s.status);
  const [drawer, setDrawer] = useState(false);
  const [fallback, setFallback] = useState<Dashboard>("user");
  const board = dashboardOf(pathname, fallback);

  useEffect(() => {
    rememberPage(pathname);
    // Profile and Settings keep the sidebar of the dashboard you came from.

    setFallback(lastBoard());
  }, [pathname]);

  useEffect(() => {
    if (status === "anonymous") {
      router.replace(`/login?next=${encodeURIComponent(pathname)}`);
    }
  }, [status, pathname, router]);

  return (
    <div className="min-h-screen bg-background">
      <aside className="fixed inset-y-0 left-0 hidden w-64 border-r bg-sidebar lg:block">
        <Sidebar board={board} />
      </aside>
      <Dialog.Root open={drawer} onOpenChange={(next) => setDrawer(next)}>
        <Dialog.Portal>
          <Dialog.Backdrop className="fixed inset-0 z-50 bg-black/40 lg:hidden" />
          <Dialog.Popup
            aria-label="Navigation"
            className="fixed inset-y-0 left-0 z-50 w-72 border-r bg-sidebar shadow-xl lg:hidden"
          >
            <Sidebar board={board} onNavigate={() => setDrawer(false)} />
          </Dialog.Popup>
        </Dialog.Portal>
      </Dialog.Root>
      <div className="lg:pl-64">
        <header className="sticky top-0 z-30 flex h-16 items-center gap-2 border-b bg-background/85 px-4 backdrop-blur-md sm:px-6">
          <button
            type="button"
            aria-label="Open navigation"
            onClick={() => setDrawer(true)}
            className="inline-flex size-9 items-center justify-center rounded-lg hover:bg-muted lg:hidden"
          >
            <Menu className="size-5" />
          </button>
          <div className="ml-auto flex items-center gap-1">
            <DemoDrawer />
            <ThemeToggle />
            {status === "authenticated" ? (
              <>
                <NotificationsBell />
                <div className="ml-1">
                  <UserMenu />
                </div>
              </>
            ) : null}
          </div>
        </header>
        <main className="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6">
          {status === "authenticated" ? (
            children
          ) : (
            <div className="space-y-4" aria-busy="true">
              <Skeleton className="h-9 w-56" />
              <Skeleton className="h-40" />
            </div>
          )}
        </main>
      </div>
      {status === "authenticated" ? <FirstNamePrompt /> : null}
    </div>
  );
}
