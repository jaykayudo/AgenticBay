"use client";

import { Popover } from "@base-ui/react/popover";
import { Bell, Settings } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { EmptyState, ErrorState, Skeleton, timeAgo } from "@/components/kit";
import { useMarkAllRead, useMarkRead, useNotifications } from "@/lib/api/queries";
import type { Notification } from "@/lib/api/types";
import { actionFor } from "@/lib/notifications/actions";
import { useNotificationSocket } from "@/lib/notifications/socket";
import { cn } from "@/lib/utils";

/** The bell in the top bar and its fixed-size popover (research 24). */
export function NotificationsBell() {
  useNotificationSocket();
  const [open, setOpen] = useState(false);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const all = useNotifications(false);
  const unread = all.data?.pages[0]?.unreadCount ?? 0;

  return (
    <Popover.Root open={open} onOpenChange={(next) => setOpen(next)}>
      <Popover.Trigger
        aria-label={unread ? `Notifications, ${unread} unread` : "Notifications"}
        className="relative inline-flex size-9 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground"
      >
        <Bell className="size-[18px]" />
        {unread ? (
          <span className="tabular absolute top-1 right-1 min-w-4 rounded-full bg-status-danger px-1 text-[10px] leading-4 font-semibold text-white">
            {unread > 99 ? "99+" : unread}
          </span>
        ) : null}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner align="end" sideOffset={8} className="z-50">
          <Popover.Popup className="flex h-[520px] max-h-[calc(100vh-5rem)] w-[400px] max-w-[calc(100vw-1rem)] flex-col overflow-hidden rounded-xl border bg-popover text-popover-foreground shadow-xl outline-none">
            <Panel
              unreadOnly={unreadOnly}
              setUnreadOnly={setUnreadOnly}
              onNavigate={() => setOpen(false)}
            />
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}

function Panel({
  unreadOnly,
  setUnreadOnly,
  onNavigate,
}: {
  unreadOnly: boolean;
  setUnreadOnly: (v: boolean) => void;
  onNavigate: () => void;
}) {
  const query = useNotifications(unreadOnly);
  const markAll = useMarkAllRead();
  const sentinel = useRef<HTMLDivElement>(null);
  const items = query.data?.pages.flatMap((page) => page.items) ?? [];
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = query;

  useEffect(() => {
    const node = sentinel.current;
    if (!node) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting && hasNextPage && !isFetchingNextPage) void fetchNextPage();
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  return (
    <>
      <div className="flex items-center justify-between border-b px-4 py-3">
        <p className="font-display text-base font-semibold">Notifications</p>
        <Link
          href="/settings?tab=notifications"
          onClick={onNavigate}
          aria-label="Notification settings"
          className="inline-flex size-8 items-center justify-center rounded-md text-muted-foreground hover:bg-muted"
        >
          <Settings className="size-4" />
        </Link>
      </div>
      <div className="flex items-center justify-between px-4 py-2 text-sm">
        <div role="tablist" className="flex gap-1">
          {[
            { label: "All", value: false },
            { label: "Unread", value: true },
          ].map((tab) => (
            <button
              key={tab.label}
              role="tab"
              type="button"
              aria-selected={unreadOnly === tab.value}
              onClick={() => setUnreadOnly(tab.value)}
              className="rounded-full px-3 py-1 font-medium text-muted-foreground aria-selected:bg-muted aria-selected:text-foreground"
            >
              {tab.label}
            </button>
          ))}
        </div>
        <button
          type="button"
          disabled={markAll.isPending}
          onClick={() => markAll.mutate()}
          className="text-primary hover:underline disabled:opacity-50"
        >
          Mark all as read
        </button>
      </div>
      <div className="flex-1 overflow-y-auto">
        {query.isPending ? (
          <div className="space-y-3 p-4">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-16" />
            ))}
          </div>
        ) : query.isError ? (
          <ErrorState
            className="m-4"
            message="Notifications didn't load."
            onRetry={() => query.refetch()}
          />
        ) : items.length === 0 ? (
          <EmptyState
            className="m-4 border-none"
            title={unreadOnly ? "You're all caught up" : "No notifications yet"}
            description="Payments, jobs and account updates appear here."
          />
        ) : (
          <ul>
            {items.map((item) => (
              <Item key={item.id} item={item} onNavigate={onNavigate} />
            ))}
          </ul>
        )}
        <div ref={sentinel} className="h-4" />
        {isFetchingNextPage ? (
          <p className="pb-3 text-center text-xs text-muted-foreground">Loading…</p>
        ) : null}
      </div>
    </>
  );
}

function Item({ item, onNavigate }: { item: Notification; onNavigate: () => void }) {
  const markRead = useMarkRead();
  const action = actionFor({ type: item.notificationType, data: item.data });
  return (
    <li
      className={cn(
        "border-b px-4 py-3 last:border-b-0",
        item.isRead ? "bg-transparent" : "bg-primary/5"
      )}
      onClick={() => {
        if (!item.isRead && !markRead.isPending) markRead.mutate(item.id);
      }}
    >
      <div className="flex items-start gap-2">
        {!item.isRead ? (
          <span
            role="img"
            aria-label="Unread"
            className="mt-1.5 size-2 shrink-0 rounded-full bg-primary"
          />
        ) : null}
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold">{item.title}</p>
          <p className="mt-0.5 text-sm text-muted-foreground">{item.body}</p>
          <div className="mt-1.5 flex items-center justify-between gap-2">
            <time className="text-xs text-muted-foreground" dateTime={item.createdAt}>
              {timeAgo(item.createdAt)}
            </time>
            {action ? (
              <Link
                href={action.href}
                onClick={() => {
                  if (!item.isRead) markRead.mutate(item.id);
                  onNavigate();
                }}
                className="text-xs font-semibold text-primary hover:underline"
              >
                {action.label}
              </Link>
            ) : null}
          </div>
        </div>
      </div>
    </li>
  );
}
