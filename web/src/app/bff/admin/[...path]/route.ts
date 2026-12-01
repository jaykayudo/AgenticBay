import { type NextRequest, NextResponse } from "next/server";

import { ADMIN_REFRESH_COOKIE, SERVER_API_URL } from "@/lib/config";

/**
 * The admin console's backend-for-frontend (Phase 18). Like /bff/auth for users, the
 * browser never sees the admin refresh token: these handlers call the backend's admin
 * sign-in routes server-side and keep the refresh token in its own httpOnly,
 * SameSite=Strict cookie. The browser gets the short-lived access token only.
 *
 *   POST /bff/admin/login          email + password → an MFA token (passed through)
 *   POST /bff/admin/totp/setup     the TOTP secret on first sign-in (passed through)
 *   POST /bff/admin/totp/verify    the TOTP code → signed in (+ recovery codes, once)
 *   POST /bff/admin/recovery       a recovery code → signed in
 *   POST /bff/admin/refresh        a new access token from the cookie (rotates it)
 *   POST /bff/admin/logout         ends the backend session, clears the cookie
 */

const PASS_THROUGH = new Set(["login", "totp/setup"]);
const SIGN_IN = new Set(["totp/verify", "recovery"]);
const REFRESH_SECONDS = Number(process.env.ADMIN_REFRESH_TOKEN_SECONDS ?? 8 * 60 * 60);

type BackendSession = {
  accessToken?: string;
  refreshToken?: string;
  expiresIn?: number;
  admin?: unknown;
  recoveryCodes?: string[];
};

function forwardHeaders(request: NextRequest, authorization?: string): HeadersInit {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const userAgent = request.headers.get("user-agent");
  if (userAgent) headers["User-Agent"] = userAgent;
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) headers["X-Forwarded-For"] = forwarded;
  const auth = authorization ?? request.headers.get("authorization");
  if (auth) headers.Authorization = auth;
  return headers;
}

function setRefreshCookie(response: NextResponse, token: string): void {
  response.cookies.set(ADMIN_REFRESH_COOKIE, token, {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "strict",
    path: "/",
    maxAge: REFRESH_SECONDS,
  });
}

function clearRefreshCookie(response: NextResponse): void {
  response.cookies.set(ADMIN_REFRESH_COOKIE, "", {
    httpOnly: true,
    sameSite: "strict",
    path: "/",
    maxAge: 0,
  });
}

/** The backend's `admin_access` cookie (read by the Flower proxy), if it set one. */
function copyAccessCookie(backend: Response, response: NextResponse): void {
  const cookie = backend.headers.get("set-cookie");
  if (cookie && cookie.startsWith("admin_access=")) response.headers.append("set-cookie", cookie);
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

async function backendPost(
  request: NextRequest,
  path: string,
  body: string,
  authorization?: string
): Promise<Response> {
  return fetch(`${SERVER_API_URL}/api/admin/auth/${path}`, {
    method: "POST",
    headers: forwardHeaders(request, authorization),
    body,
    cache: "no-store",
  });
}

function sessionResponse(backend: Response, session: BackendSession): NextResponse {
  const response = NextResponse.json({
    accessToken: session.accessToken ?? "",
    expiresIn: session.expiresIn ?? 0,
    admin: session.admin ?? null,
    recoveryCodes: session.recoveryCodes ?? [],
  });
  if (session.refreshToken) setRefreshCookie(response, session.refreshToken);
  copyAccessCookie(backend, response);
  return response;
}

async function signIn(request: NextRequest, path: string): Promise<NextResponse> {
  const backend = await backendPost(request, path, await request.text());
  if (!backend.ok) return passThrough(backend);
  return sessionResponse(backend, (await backend.json()) as BackendSession);
}

async function refresh(request: NextRequest): Promise<NextResponse> {
  const token = request.cookies.get(ADMIN_REFRESH_COOKIE)?.value;
  if (!token) return NextResponse.json({ detail: "Not signed in." }, { status: 401 });
  const backend = await backendPost(request, "refresh", JSON.stringify({ refreshToken: token }));
  if (!backend.ok) {
    const response = NextResponse.json({ detail: "Session expired." }, { status: 401 });
    clearRefreshCookie(response);
    return response;
  }
  return sessionResponse(backend, (await backend.json()) as BackendSession);
}

async function logout(request: NextRequest): Promise<NextResponse> {
  const authorization = request.headers.get("authorization");
  if (authorization) {
    await backendPost(request, "logout", "", authorization).catch(() => undefined);
  }
  const response = new NextResponse(null, { status: 204 });
  clearRefreshCookie(response);
  response.cookies.set("admin_access", "", { path: "/", maxAge: 0 });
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
  if (PASS_THROUGH.has(path)) {
    return passThrough(await backendPost(request, path, await request.text()));
  }
  return NextResponse.json({ detail: "Not found." }, { status: 404 });
}
