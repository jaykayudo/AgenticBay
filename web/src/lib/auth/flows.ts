"use client";

import { api, unwrap } from "@/lib/api/client";
import { type SignInPath, type SignInResult, bffSignIn } from "@/lib/auth/bff";
import { useSession } from "@/lib/auth/session";

/** Where a signed-in user goes when there's no `next`. */
export const DEFAULT_AFTER_SIGN_IN = "/user-dashboard/sessions";

/** Only same-site paths are followed after sign-in. */
export function safeNext(next: string | null | undefined): string {
  return next && next.startsWith("/") && !next.startsWith("//") ? next : DEFAULT_AFTER_SIGN_IN;
}

/** Sign in through the BFF and keep the access token in memory. */
export async function signIn(path: SignInPath, body: unknown): Promise<SignInResult> {
  const result = await bffSignIn(path, body, useSession.getState().accessToken);
  useSession.getState().setAccessToken(result.accessToken);
  return result;
}

export function register(body: {
  email: string;
  password: string;
  firstName: string;
  lastName: string | null;
}) {
  return unwrap(api.POST("/api/auth/password/register", { body }));
}

export function sendEmailCode(email: string) {
  return unwrap(api.POST("/api/auth/email/send-otp", { body: { email } }));
}

export function forgotPassword(email: string) {
  return unwrap(api.POST("/api/auth/password/forgot", { body: { email } }));
}

export function resetPassword(token: string, newPassword: string) {
  return unwrap(
    api.POST("/api/auth/password/reset", { body: { token, new_password: newPassword } })
  );
}

/** Go to Google; it returns to /auth/callback (sign-in, or linking when signed in). */
export async function startGoogle(intent: "signin" | "link", next?: string | null): Promise<void> {
  const { auth_url } = await unwrap(
    api.GET("/api/auth/google", { params: { query: { intent, next: next ?? undefined } } })
  );
  window.location.assign(auth_url);
}

export const PASSWORD_MIN = 10;

/** 0–4 for the meter; the backend's policy (length, not the email, not breached) decides. */
export function passwordStrength(password: string): number {
  if (!password) return 0;
  let score = password.length >= PASSWORD_MIN ? 1 : 0;
  if (password.length >= 14) score += 1;
  if (/[a-z]/.test(password) && /[A-Z]/.test(password)) score += 1;
  if (/\d/.test(password) && /[^A-Za-z0-9]/.test(password)) score += 1;
  return Math.min(4, score);
}
