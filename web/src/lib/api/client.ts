import createClient from "openapi-fetch";

import { refreshAccessToken, useSession } from "@/lib/auth/session";
import { API_URL } from "@/lib/config";

import { toApiError } from "./errors";
import type { paths } from "./schema";

/** Adds the access token; on a 401 refreshes once and retries the same request. */
async function authFetch(request: Request): Promise<Response> {
  const retry = request.clone();
  const token = useSession.getState().accessToken;
  if (token) request.headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(request);
  if (response.status !== 401 || !token) return response;
  const fresh = await refreshAccessToken();
  if (!fresh) return response;
  retry.headers.set("Authorization", `Bearer ${fresh}`);
  return fetch(retry);
}

/** The typed client for every backend route (types from schema.d.ts, D-83). */
export const api = createClient<paths>({ baseUrl: API_URL, fetch: authFetch });

/** Unwrap an openapi-fetch result: the data, or a thrown ApiError. */
export async function unwrap<T>(
  promise: Promise<{ data?: T; error?: unknown; response: Response }>
): Promise<T> {
  const { data, error, response } = await promise;
  if (!response.ok) {
    throw toApiError(response.status, error ?? null, response.headers.get("Retry-After"));
  }
  return data as T;
}
