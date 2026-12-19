import { toApiError } from "@/lib/api/errors";

/** The user summary every sign-in answers with. */
export type SignedInUser = {
  id: string;
  email: string;
  display_name: string | null;
  first_name: string | null;
  last_name: string | null;
  role: string;
  is_new_user: boolean;
};

export type SignInResult = {
  accessToken: string;
  expiresIn: number;
  user: SignedInUser | null;
  next: string | null;
  intent: "signin" | "link";
  linked: boolean;
};

/** Backend sign-in routes the BFF may call (it keeps their refresh token). */
export type SignInPath =
  | "password/login"
  | "password/verify-email"
  | "email/verify-otp"
  | "google/callback"
  | "github/callback";

async function call(path: string, body?: unknown, headers?: HeadersInit): Promise<Response> {
  return fetch(`/bff/auth/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
}

/** Sign in through the BFF: the refresh token becomes an httpOnly cookie. */
export async function bffSignIn(
  path: SignInPath,
  body: unknown,
  accessToken?: string | null
): Promise<SignInResult> {
  const response = await call(
    path,
    body,
    accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined
  );
  const json = await response.json().catch(() => null);
  if (!response.ok) {
    throw toApiError(response.status, json, response.headers.get("Retry-After"));
  }
  return json as SignInResult;
}

/** A new access token from the refresh cookie, or null when signed out. */
export async function bffRefresh(): Promise<string | null> {
  const response = await call("refresh");
  if (!response.ok) return null;
  const json = (await response.json()) as { accessToken?: string };
  return json.accessToken ?? null;
}

/** End this device's session and clear the cookie. */
export async function bffLogout(): Promise<void> {
  await call("logout");
}
