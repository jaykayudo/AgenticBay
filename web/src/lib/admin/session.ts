"use client";

import { create } from "zustand";

import { type AdminSignIn, adminLogoutCall, adminRefresh } from "./bff";
import type { AdminMe } from "./types";

/**
 * The admin session, separate from the user session (D-30): its access token lives
 * only in memory here; the refresh token is the httpOnly `ab_admin_rt` cookie, traded
 * through /bff/admin/refresh on load and whenever the access token expires.
 */
type Status = "loading" | "authenticated" | "anonymous";

type AdminSessionState = {
  accessToken: string | null;
  admin: AdminMe | null;
  status: Status;
  signedIn: (session: AdminSignIn) => void;
  clear: () => void;
};

export const useAdminSession = create<AdminSessionState>((set) => ({
  accessToken: null,
  admin: null,
  status: "loading",
  signedIn: (session) =>
    set((state) => ({
      accessToken: session.accessToken,
      admin: session.admin ?? state.admin,
      status: "authenticated",
    })),
  clear: () => set({ accessToken: null, admin: null, status: "anonymous" }),
}));

const channel =
  typeof window !== "undefined" && "BroadcastChannel" in window
    ? new BroadcastChannel("agentic-bay-admin-session")
    : null;

channel?.addEventListener("message", (event) => {
  if (event.data === "signed-out") useAdminSession.getState().clear();
});

let refreshing: Promise<string | null> | null = null;

/** A fresh admin access token from the cookie (one request at a time). */
export function refreshAdminToken(): Promise<string | null> {
  refreshing ??= adminRefresh()
    .then((session) => {
      if (session?.accessToken) {
        useAdminSession.getState().signedIn(session);
        return session.accessToken;
      }
      useAdminSession.getState().clear();
      return null;
    })
    .catch(() => {
      useAdminSession.getState().clear();
      return null;
    })
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

/** On first load: signed in if the admin cookie is still good. */
export async function ensureAdminSession(): Promise<void> {
  if (useAdminSession.getState().accessToken) return;
  await refreshAdminToken();
}

/** Sign out here and in every other admin tab. */
export async function adminSignOut(): Promise<void> {
  await adminLogoutCall(useAdminSession.getState().accessToken).catch(() => undefined);
  useAdminSession.getState().clear();
  channel?.postMessage("signed-out");
}
