"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { toast } from "sonner";

import { keys } from "@/lib/api/keys";
import type { NotificationPages } from "@/lib/api/queries";
import type { Notification } from "@/lib/api/types";
import { refreshAccessToken, useSession } from "@/lib/auth/session";
import { WS_URL } from "@/lib/config";

/** The socket sends `type`; the REST list says `notificationType`. */
type SocketNotification = Omit<Notification, "notificationType"> & {
  type: Notification["notificationType"];
};

export function fromSocket(message: SocketNotification): Notification {
  const { type, ...rest } = message;
  return {
    ...rest,
    notificationType: type,
    data: rest.data ?? {},
    createdAt: rest.createdAt ?? new Date().toISOString(),
  };
}

/** Put a live notification at the top of both lists and bump the unread count. */
export function prependNotification(
  pages: NotificationPages | undefined,
  item: Notification
): NotificationPages | undefined {
  if (!pages || pages.pages.length === 0) return pages;
  const [first, ...rest] = pages.pages;
  if (first.items.some((n) => n.id === item.id)) return pages;
  return {
    ...pages,
    pages: [
      {
        ...first,
        items: [item, ...first.items],
        unreadCount: first.unreadCount + (item.isRead ? 0 : 1),
      },
      ...rest.map((page) => ({ ...page, unreadCount: page.unreadCount + (item.isRead ? 0 : 1) })),
    ],
  };
}

/** Live notifications over /api/notifications/ws, reconnecting with backoff. */
export function useNotificationSocket(): void {
  const token = useSession((s) => s.accessToken);
  const client = useQueryClient();

  useEffect(() => {
    if (!token) return;
    let socket: WebSocket | null = null;
    let attempt = 0;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const connect = (accessToken: string) => {
      socket = new WebSocket(
        `${WS_URL}/api/notifications/ws?token=${encodeURIComponent(accessToken)}`
      );
      socket.onopen = () => {
        attempt = 0;
      };
      socket.onmessage = (event) => {
        let item: Notification;
        try {
          item = fromSocket(JSON.parse(event.data as string) as SocketNotification);
        } catch {
          return;
        }
        for (const unreadOnly of [false, true]) {
          client.setQueryData<NotificationPages>(keys.notifications(unreadOnly), (pages) =>
            prependNotification(pages, item)
          );
        }
        toast(item.title, { description: item.body });
      };
      socket.onclose = async (event) => {
        if (stopped) return;
        if (event.code === 4001) {
          // The token expired: the store update re-runs this effect with a new one.
          await refreshAccessToken();
          return;
        }
        attempt += 1;
        timer = setTimeout(() => connect(accessToken), Math.min(30_000, 1000 * 2 ** attempt));
      };
    };

    connect(token);
    return () => {
      stopped = true;
      clearTimeout(timer);
      socket?.close();
    };
  }, [token, client]);
}
