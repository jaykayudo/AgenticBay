"use client";

import { api, unwrap } from "@/lib/api/client";

const ID_KEY = "ab_push_subscription";

export function pushSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window
  );
}

function base64UrlToBytes(value: string): Uint8Array<ArrayBuffer> {
  const padded = (value + "=".repeat((4 - (value.length % 4)) % 4))
    .replace(/-/g, "+")
    .replace(/_/g, "/");
  const raw = atob(padded);
  const bytes = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

/** Whether this browser is subscribed right now. */
export async function pushEnabled(): Promise<boolean> {
  if (!pushSupported()) return false;
  const registration = await navigator.serviceWorker.getRegistration("/sw.js");
  return Boolean(await registration?.pushManager.getSubscription());
}

/** Ask permission (only from a click), subscribe and register with the backend. */
export async function enablePush(): Promise<void> {
  if (!pushSupported()) throw new Error("This browser doesn't support push notifications.");
  const permission = await Notification.requestPermission();
  if (permission !== "granted")
    throw new Error("Notifications are blocked for this site in your browser settings.");
  const { publicKey } = await unwrap(api.GET("/api/notifications/push/vapid-public-key"));
  const registration = await navigator.serviceWorker.register("/sw.js");
  await navigator.serviceWorker.ready;
  const subscription =
    (await registration.pushManager.getSubscription()) ??
    (await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: base64UrlToBytes(publicKey),
    }));
  const json = subscription.toJSON() as {
    endpoint: string;
    keys: { p256dh: string; auth: string };
  };
  const saved = await unwrap(
    api.POST("/api/notifications/push/subscriptions", {
      body: { endpoint: json.endpoint, keys: json.keys },
    })
  );
  try {
    localStorage.setItem(ID_KEY, saved.id);
  } catch {
    // storage blocked: disabling still unsubscribes the browser
  }
}

export async function disablePush(): Promise<void> {
  const registration = await navigator.serviceWorker.getRegistration("/sw.js");
  await (await registration?.pushManager.getSubscription())?.unsubscribe();
  let id: string | null = null;
  try {
    id = localStorage.getItem(ID_KEY);
    localStorage.removeItem(ID_KEY);
  } catch {
    id = null;
  }
  if (id) {
    await unwrap(
      api.DELETE("/api/notifications/push/subscriptions/{subscription_id}", {
        params: { path: { subscription_id: id } },
      })
    ).catch(() => undefined);
  }
}
