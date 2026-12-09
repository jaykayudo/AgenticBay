"use client";

import { Menu } from "@base-ui/react/menu";
import { useQueryClient } from "@tanstack/react-query";
import { LayoutDashboard, LogOut, Settings, User } from "lucide-react";
import { useRouter } from "next/navigation";

import { Avatar } from "@/components/kit";
import { useMe } from "@/lib/api/queries";
import { signOut } from "@/lib/auth/session";

const ITEM =
  "flex w-full cursor-default items-center gap-2.5 rounded-md px-2.5 py-2 text-sm outline-none data-[highlighted]:bg-muted";

/** The account menu; `showDashboard` adds a link to the dashboard (on the public pages). */
export function UserMenu({ showDashboard = false }: { showDashboard?: boolean }) {
  const { data: me } = useMe();
  const router = useRouter();
  const client = useQueryClient();
  const name = me?.displayName || me?.firstName || me?.email || "Account";

  return (
    <Menu.Root>
      <Menu.Trigger
        aria-label="Account menu"
        className="rounded-full outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        <Avatar name={name} src={me?.avatarUrl} size={32} />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Positioner align="end" sideOffset={8} className="z-50">
          <Menu.Popup className="w-60 rounded-xl border bg-popover p-1.5 text-popover-foreground shadow-lg outline-none">
            <div className="px-2.5 py-2">
              <p className="truncate text-sm font-semibold">{name}</p>
              {me?.email ? (
                <p className="truncate text-xs text-muted-foreground">{me.email}</p>
              ) : null}
            </div>
            <div className="my-1 h-px bg-border" />
            {showDashboard ? (
              <Menu.Item className={ITEM} onClick={() => router.push("/user-dashboard")}>
                <LayoutDashboard className="size-4" /> Dashboard
              </Menu.Item>
            ) : null}
            <Menu.Item className={ITEM} onClick={() => router.push("/profile")}>
              <User className="size-4" /> Profile
            </Menu.Item>
            <Menu.Item className={ITEM} onClick={() => router.push("/settings")}>
              <Settings className="size-4" /> Settings
            </Menu.Item>
            <div className="my-1 h-px bg-border" />
            <Menu.Item
              className={ITEM}
              onClick={async () => {
                await signOut();
                client.clear();
                router.replace("/login");
              }}
            >
              <LogOut className="size-4" /> Log out
            </Menu.Item>
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}
