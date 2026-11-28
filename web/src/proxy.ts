import { type NextRequest, NextResponse } from "next/server";

import { REFRESH_COOKIE } from "@/lib/config";

/**
 * Optimistic redirects only (the API enforces access): a signed-out visitor to a
 * dashboard page goes to /login?next=…, and a signed-in visitor to an auth page goes
 * to the dashboard. "Signed in" here just means the refresh cookie is present.
 */
const PROTECTED = ["/user-dashboard", "/agent-dashboard", "/profile", "/settings"];
const PUBLIC_ONLY = ["/login", "/register", "/forgot-password"];
const HOME = "/user-dashboard/sessions";

function safeNext(value: string | null): string | null {
  return value && value.startsWith("/") && !value.startsWith("//") ? value : null;
}

export function proxy(request: NextRequest): NextResponse {
  const { pathname, search } = request.nextUrl;
  const signedIn = Boolean(request.cookies.get(REFRESH_COOKIE)?.value);

  if (!signedIn && PROTECTED.some((prefix) => pathname.startsWith(prefix))) {
    const url = new URL("/login", request.url);
    url.searchParams.set("next", `${pathname}${search}`);
    return NextResponse.redirect(url);
  }
  if (signedIn && PUBLIC_ONLY.some((prefix) => pathname.startsWith(prefix))) {
    const next = safeNext(request.nextUrl.searchParams.get("next"));
    return NextResponse.redirect(new URL(next ?? HOME, request.url));
  }
  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!api|bff|_next/static|_next/image|favicon.ico|chains|fonts).*)"],
};
