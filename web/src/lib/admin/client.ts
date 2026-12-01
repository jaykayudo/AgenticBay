"use client";

import {
  type QueryKey,
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryOptions,
} from "@tanstack/react-query";

import { ApiError, toApiError } from "@/lib/api/errors";
import { API_URL } from "@/lib/config";

import { ensureAdminSession, refreshAdminToken, useAdminSession } from "./session";
import { requestStepUp } from "./step-up";

/**
 * The admin API client. Every call carries the admin access token; a 401 refreshes it
 * once and retries; a 403 `STEP_UP_REQUIRED` asks for a TOTP code (the step-up modal)
 * and retries with the step-up token, so the form never has to be filled in again.
 *
 * Paths are the backend's, without `/api`: `/admin/users`, `/admin/auth/me`.
 */

export type Query = Record<string, string | number | boolean | null | undefined>;
type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export function adminUrl(path: string, query?: Query): string {
  const url = new URL(`${API_URL}/api${path}`);
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== "") {
      url.searchParams.set(key, String(value));
    }
  }
  return url.toString();
}

async function send(
  method: Method,
  url: string,
  body: unknown,
  token: string | null,
  stepUp?: string
): Promise<Response> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  if (stepUp) headers["X-Admin-Step-Up"] = stepUp;
  return fetch(url, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

async function readError(response: Response): Promise<ApiError> {
  const body = await response.json().catch(() => null);
  return toApiError(response.status, body, response.headers.get("Retry-After"));
}

/** One admin API call (see the module doc). */
export async function adminRequest<T>(
  method: Method,
  path: string,
  options: { query?: Query; body?: unknown } = {}
): Promise<T> {
  await ensureAdminSession();
  const url = adminUrl(path, options.query);
  let token = useAdminSession.getState().accessToken;
  let response = await send(method, url, options.body, token);
  if (response.status === 401 && token) {
    token = await refreshAdminToken();
    if (token) response = await send(method, url, options.body, token);
  }
  if (response.status === 403) {
    const error = await readError(response);
    if (error.code !== "STEP_UP_REQUIRED") throw error;
    const stepUp = await requestStepUp(error.message);
    if (!stepUp)
      throw new ApiError(403, "Cancelled: no TOTP code was given.", { code: "STEP_UP_CANCELLED" });
    response = await send(
      method,
      url,
      options.body,
      useAdminSession.getState().accessToken,
      stepUp
    );
  }
  if (!response.ok) throw await readError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/** The step-up token for a TOTP code (used by the step-up modal). */
export async function stepUpToken(code: string): Promise<string> {
  const token = useAdminSession.getState().accessToken;
  const response = await send("POST", adminUrl("/admin/auth/step-up"), { code }, token);
  if (!response.ok) throw await readError(response);
  return ((await response.json()) as { stepUpToken: string }).stepUpToken;
}

export function adminKey(path: string, query?: Query): QueryKey {
  return ["admin", path, query ?? {}];
}

/** A GET against the admin API, cached under ["admin", path, query]. */
export function useAdminQuery<T>(
  path: string | null,
  query?: Query,
  options: Omit<UseQueryOptions<T, ApiError>, "queryKey" | "queryFn"> = {}
) {
  const ready = useAdminSession((s) => s.status === "authenticated");
  return useQuery<T, ApiError>({
    queryKey: adminKey(path ?? "", query),
    queryFn: () => adminRequest<T>("GET", path as string, { query }),
    enabled: ready && path !== null && (options.enabled ?? true),
    ...options,
  });
}

/** A write against the admin API; every admin query is refetched after it succeeds. */
export function useAdminMutation<TVariables = void, TResult = unknown>(
  method: Exclude<Method, "GET">,
  path: string | ((variables: TVariables) => string),
  body?: (variables: TVariables) => unknown
) {
  const client = useQueryClient();
  return useMutation<TResult, ApiError, TVariables>({
    mutationFn: (variables) =>
      adminRequest<TResult>(method, typeof path === "function" ? path(variables) : path, {
        body: body ? body(variables) : ((variables as unknown) ?? undefined),
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["admin"] }),
  });
}
