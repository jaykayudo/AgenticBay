import { type NextRequest, NextResponse } from "next/server";

import { REFRESH_COOKIE, SERVER_API_URL } from "@/lib/config";

/**
 * The backend-for-frontend for sign-in (Phase 12). The browser never sees a refresh
 * token: these handlers call the backend's sign-in routes server-side, keep the
 * refresh token in an httpOnly cookie, and hand the browser only the short-lived
 * access token.
 *
 *   POST /bff/auth/{password/login, password/verify-email, email/verify-otp, google/callback,
 *                   github/callback}
 *   POST /bff/auth/refresh   → a new access token from the cookie (rotates it)
 *   POST /bff/auth/logout    → ends the backend session, clears the cookie
 */

const SIGN_IN = new Set([
  "password/login",
  "password/verify-email",
  "email/verify-otp",
  "google/callback",
  "github/callback",
]);
const REFRESH_DAYS = Number(process.env.REFRESH_TOKEN_EXPIRE_DAYS ?? 30);

type BackendTokens = {
  access_token?: string | null;
  refresh_token?: string | null;
  expires_in?: number | null;
  user?: unknown;
  next?: string | null;
  intent?: "signin" | "link";
  linked?: boolean;
};

function forwardHeaders(request: NextRequest): HeadersInit {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const userAgent = request.headers.get("user-agent");
  if (userAgent) headers["User-Agent"] = userAgent;
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) headers["X-Forwarded-For"] = forwarded;
  const authorization = request.headers.get("authorization");
  if (authorization) headers.Authorization = authorization;
  return headers;
}

function setRefreshCookie(response: NextResponse, token: string): void {
  response.cookies.set(REFRESH_COOKIE, token, {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: REFRESH_DAYS * 24 * 60 * 60,
  });
}

function clearRefreshCookie(response: NextResponse): void {
  response.cookies.set(REFRESH_COOKIE, "", { httpOnly: true, path: "/", maxAge: 0 });
}

async function passThrough(backend: Response): Promise<NextResponse> {
  const body = await backend.text();
  const response = new NextResponse(body || null, {
    status: backend.status,
    headers: { "Content-Type": backend.headers.get("Content-Type") ?? "application/json" },
  });
  const retryAfter = backend.headers.get("Retry-After");
  if (retryAfter) response.headers.set("Retry-After", retryAfter);
  return response;
}

async function signIn(request: NextRequest, path: string): Promise<NextResponse> {
  const backend = await fetch(`${SERVER_API_URL}/api/auth/${path}`, {
    method: "POST",
    headers: forwardHeaders(request),
    body: await request.text(),
    cache: "no-store",
  });
  if (!backend.ok) return passThrough(backend);
  const tokens = (await backend.json()) as BackendTokens;
  const response = NextResponse.json({
    accessToken: tokens.access_token ?? "",
    expiresIn: tokens.expires_in ?? 0,
    user: tokens.user ?? null,
    next: tokens.next ?? null,
    intent: tokens.intent ?? "signin",
    linked: Boolean(tokens.linked),
  });
  if (tokens.refresh_token) setRefreshCookie(response, tokens.refresh_token);
  return response;
}

async function refresh(request: NextRequest): Promise<NextResponse> {
  const token = request.cookies.get(REFRESH_COOKIE)?.value;
  if (!token) return NextResponse.json({ detail: "Not signed in." }, { status: 401 });
  const backend = await fetch(`${SERVER_API_URL}/api/auth/refresh`, {
    method: "POST",
    headers: forwardHeaders(request),
    body: JSON.stringify({ refresh_token: token }),
    cache: "no-store",
  });
  if (!backend.ok) {
    const response = NextResponse.json({ detail: "Session expired." }, { status: 401 });
    clearRefreshCookie(response);
    return response;
  }
  const tokens = (await backend.json()) as BackendTokens;
  const response = NextResponse.json({
    accessToken: tokens.access_token,
    expiresIn: tokens.expires_in,
  });
  if (tokens.refresh_token) setRefreshCookie(response, tokens.refresh_token);
  return response;
}

async function logout(request: NextRequest): Promise<NextResponse> {
  const token = request.cookies.get(REFRESH_COOKIE)?.value;
  if (token) {
    await fetch(`${SERVER_API_URL}/api/auth/logout`, {
      method: "POST",
      headers: forwardHeaders(request),
      body: JSON.stringify({ refresh_token: token }),
      cache: "no-store",
    }).catch(() => undefined);
  }
  const response = new NextResponse(null, { status: 204 });
  clearRefreshCookie(response);
  return response;
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<NextResponse> {
  const path = (await context.params).path.join("/");
  if (path === "refresh") return refresh(request);
  if (path === "logout") return logout(request);
  if (SIGN_IN.has(path)) return signIn(request, path);
  return NextResponse.json({ detail: "Not found." }, { status: 404 });
}
