import { toApiError } from "@/lib/api/errors";

import type { AdminMe } from "./types";

/** Talks to /bff/admin/*: the admin refresh token stays in an httpOnly cookie. */

export type AdminSignIn = {
  accessToken: string;
  expiresIn: number;
  admin: AdminMe | null;
  recoveryCodes: string[];
};

export type MfaPending = { mfaToken: string; totpEnrolled: boolean; expiresIn: number };

async function call(path: string, body?: unknown, headers?: HeadersInit): Promise<Response> {
  return fetch(`/bff/admin/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
}

async function json<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => null);
  if (!response.ok) throw toApiError(response.status, body, response.headers.get("Retry-After"));
  return body as T;
}

/** Step 1: email and password. */
export async function adminLogin(email: string, password: string): Promise<MfaPending> {
  return json(await call("login", { email, password }));
}

/** First sign-in: the secret to add to an authenticator app. */
export async function adminTotpSetup(
  mfaToken: string
): Promise<{ secret: string; otpauthUri: string }> {
  return json(await call("totp/setup", { mfaToken }));
}

/** Step 2: a TOTP code (or, with `recovery`, a recovery code). */
export async function adminVerify(
  mfaToken: string,
  code: string,
  recovery = false
): Promise<AdminSignIn> {
  return json(await call(recovery ? "recovery" : "totp/verify", { mfaToken, code }));
}

/** A new access token from the cookie, or null when signed out. */
export async function adminRefresh(): Promise<AdminSignIn | null> {
  const response = await call("refresh");
  if (!response.ok) return null;
  return (await response.json()) as AdminSignIn;
}

/** End this session (the access token identifies it) and clear the cookie. */
export async function adminLogoutCall(accessToken: string | null): Promise<void> {
  await call("logout", undefined, accessToken ? { Authorization: `Bearer ${accessToken}` } : {});
}
