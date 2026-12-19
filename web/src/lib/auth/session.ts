"use client";

import { create } from "zustand";

import { bffLogout, bffRefresh } from "@/lib/auth/bff";

/** The access token lives only in memory (D-83 data layer); the refresh token is
 * an httpOnly cookie the browser can't read. A reload calls `ensureSession`, which
 * trades the cookie for a new access token through /bff/auth/refresh. */
type Status = "loading" | "authenticated" | "anonymous";

type SessionState = {
  accessToken: string | null;
  status: Status;
  setAccessToken: (token: string) => void;
  clear: () => void;
};

export const useSession = create<SessionState>((set) => ({
  accessToken: null,
  status: "loading",
  setAccessToken: (token) => set({ accessToken: token, status: "authenticated" }),
  clear: () => set({ accessToken: null, status: "anonymous" }),
}));

const channel =
  typeof window !== "undefined" && "BroadcastChannel" in window
    ? new BroadcastChannel("agentic-bay-session")
    : null;

channel?.addEventListener("message", (event) => {
  if (event.data === "signed-out") {
    useSession.getState().clear();
  }
});

let refreshing: Promise<string | null> | null = null;

/** A fresh access token from the refresh cookie (one request at a time). */
export function refreshAccessToken(): Promise<string | null> {
  refreshing ??= bffRefresh()
    .then((token) => {
      if (token) {
        useSession.getState().setAccessToken(token);
      } else {
        useSession.getState().clear();
      }
      return token;
    })
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

/** On first load: become signed in if the refresh cookie is still good. */
export async function ensureSession(): Promise<void> {
  const { accessToken } = useSession.getState();
  if (accessToken) return;
  await refreshAccessToken();
}

/**
 * Sign out here and in every other tab, then load the login page. This is a full page
 * load on purpose: while signed in, the router may have prefetched /login and cached the
 * proxy's redirect to the dashboard, and router.replace("/login") would follow it.
 */
export async function signOut(): Promise<void> {
  await bffLogout().catch(() => undefined);
  useSession.getState().clear();
  channel?.postMessage("signed-out");
  window.location.replace("/login");
}
