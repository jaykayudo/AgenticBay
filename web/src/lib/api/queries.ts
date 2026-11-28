"use client";

import {
  type InfiniteData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { useSession } from "@/lib/auth/session";

import { api, unwrap } from "./client";
import { keys } from "./keys";
import type {
  ApiKeyCreate,
  LimitsUpdate,
  NotificationList,
  Preferences,
  ProfileUpdate,
} from "./types";

function useSignedIn(): boolean {
  return useSession((state) => state.status === "authenticated");
}

// ── Account ──────────────────────────────────────────────────────────────────

export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: () => unwrap(api.GET("/api/me")),
    enabled: useSignedIn(),
    staleTime: 60_000,
  });
}

export function useUpdateMe() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ProfileUpdate) => unwrap(api.PATCH("/api/me", { body })),
    onSuccess: (me) => client.setQueryData(keys.me, me),
  });
}

export function useAuthProviders() {
  return useQuery({
    queryKey: keys.authProviders,
    queryFn: () => unwrap(api.GET("/api/me/auth-providers")),
    enabled: useSignedIn(),
  });
}

export function useUnlinkGoogle() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        api.DELETE("/api/me/auth-providers/{provider}", {
          params: { path: { provider: "google" } },
        })
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.authProviders }),
  });
}

export function useSendEmailChangeCode() {
  return useMutation({ mutationFn: () => unwrap(api.POST("/api/me/email/change/code")) });
}

export function useStartEmailChange() {
  return useMutation({
    mutationFn: (body: { newEmail: string; password?: string; code?: string }) =>
      unwrap(api.POST("/api/me/email/change", { body })),
  });
}

export function useVerifyEmailChange() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { newEmail: string; code: string }) =>
      unwrap(api.POST("/api/me/email/verify", { body })),
    onSuccess: (me) => client.setQueryData(keys.me, me),
  });
}

export function useChangePassword() {
  return useMutation({
    mutationFn: (body: { current_password: string; new_password: string }) =>
      unwrap(api.POST("/api/auth/password/change", { body })),
  });
}

export function useStartSetPassword() {
  return useMutation({ mutationFn: () => unwrap(api.POST("/api/auth/password/set/start")) });
}

export function useSetPassword() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { code: string; new_password: string }) =>
      unwrap(api.POST("/api/auth/password/set", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.me }),
  });
}

// ── Payments settings (limits) ───────────────────────────────────────────────

export function useLimits() {
  return useQuery({
    queryKey: keys.limits,
    queryFn: () => unwrap(api.GET("/api/me/limits")),
    enabled: useSignedIn(),
  });
}

export function useUpdateLimits() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: LimitsUpdate) => unwrap(api.PATCH("/api/me/limits", { body })),
    onSuccess: (limits) => client.setQueryData(keys.limits, limits),
  });
}

// ── Security ─────────────────────────────────────────────────────────────────

export function useDevices() {
  return useQuery({
    queryKey: keys.devices,
    queryFn: () => unwrap(api.GET("/api/auth/sessions")),
    enabled: useSignedIn(),
  });
}

export function useRevokeDevice() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (sessionId: string) =>
      unwrap(
        api.DELETE("/api/auth/sessions/{session_id}", {
          params: { path: { session_id: sessionId } },
        })
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.devices }),
  });
}

export function useLogoutAll() {
  return useMutation({ mutationFn: () => unwrap(api.POST("/api/auth/logout-all")) });
}

// ── API keys ─────────────────────────────────────────────────────────────────

export function useApiKeys() {
  return useQuery({
    queryKey: keys.apiKeys,
    queryFn: () => unwrap(api.GET("/api/keys")),
    enabled: useSignedIn(),
  });
}

export function useApiKeyLimits() {
  return useQuery({
    queryKey: keys.apiKeyLimits,
    queryFn: () => unwrap(api.GET("/api/keys/limits/current")),
    enabled: useSignedIn(),
  });
}

export function useCreateApiKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ApiKeyCreate) => unwrap(api.POST("/api/keys", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.apiKeys }),
  });
}

export function useRotateApiKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (keyId: string) =>
      unwrap(api.POST("/api/keys/{key_id}/rotate", { params: { path: { key_id: keyId } } })),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.apiKeys }),
  });
}

export function useRevokeApiKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (keyId: string) =>
      unwrap(api.DELETE("/api/keys/{key_id}", { params: { path: { key_id: keyId } } })),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.apiKeys }),
  });
}

// ── Notifications ────────────────────────────────────────────────────────────

const PAGE_SIZE = 20;

export function useNotifications(unreadOnly: boolean) {
  return useInfiniteQuery({
    queryKey: keys.notifications(unreadOnly),
    queryFn: ({ pageParam }) =>
      unwrap(
        api.GET("/api/notifications", {
          params: { query: { page: pageParam, page_size: PAGE_SIZE, unreadOnly } },
        })
      ),
    initialPageParam: 1,
    getNextPageParam: (last: NotificationList) =>
      last.meta.hasNext ? last.meta.page + 1 : undefined,
    enabled: useSignedIn(),
  });
}

export function useMarkRead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(
        api.PATCH("/api/notifications/{notification_id}/read", {
          params: { path: { notification_id: id } },
        })
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.notificationsAll }),
  });
}

export function useMarkAllRead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => unwrap(api.PATCH("/api/notifications/read-all")),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.notificationsAll }),
  });
}

export type NotificationPages = InfiniteData<NotificationList, number>;

export function usePreferences() {
  return useQuery({
    queryKey: keys.preferences,
    queryFn: () => unwrap(api.GET("/api/notifications/preferences")),
    enabled: useSignedIn(),
  });
}

export function useUpdatePreferences() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { categories: Record<string, Record<string, boolean>> }) =>
      unwrap(api.PUT("/api/notifications/preferences", { body })),
    onSuccess: (prefs: Preferences) => client.setQueryData(keys.preferences, prefs),
  });
}

// ── Runtime ──────────────────────────────────────────────────────────────────

export function useChains() {
  return useQuery({
    queryKey: keys.chains,
    queryFn: () => unwrap(api.GET("/api/chains")),
    staleTime: 10 * 60_000,
  });
}

export function useMeta() {
  return useQuery({
    queryKey: keys.meta,
    queryFn: () => unwrap(api.GET("/api/meta")),
    staleTime: 10 * 60_000,
  });
}
