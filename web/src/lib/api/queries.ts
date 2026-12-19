"use client";

import {
  type InfiniteData,
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { useSession } from "@/lib/auth/session";

import { api, unwrap } from "./client";
import { keys } from "./keys";
import type { components, paths } from "./schema";
import type {
  ApiKeyCreate,
  LimitsUpdate,
  Meta,
  NotificationList,
  Preferences,
  ProfileUpdate,
} from "./types";

export function useSignedIn(): boolean {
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

export function useUnlinkProvider(provider: "google" | "github") {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        api.DELETE("/api/me/auth-providers/{provider}", {
          params: { path: { provider } },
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

/** The social sign-ins the backend has credentials for; none until it answers. */
export function useSignInProviders(): Meta["signInProviders"] {
  return useMeta().data?.signInProviders ?? [];
}

// ── Newsletter (public) ─────────────────────────────────────────────────────

export function useSubscribe() {
  return useMutation({
    mutationFn: ({ email, source = "home" }: { email: string; source?: string }) =>
      unwrap(api.POST("/api/newsletter/subscribe", { body: { email, source } })),
  });
}

// ── Marketplace (public) ────────────────────────────────────────────────────

/** The shared marketplace filters (FE-02), as the URL and the API name them. */
export type MarketplaceFilters = {
  categories?: string[];
  min_price?: string;
  max_price?: string;
  min_rating?: string;
  chain?: string;
  funded?: boolean;
};

export type MarketplaceSort = "relevance" | "rating" | "price_asc" | "price_desc" | "jobs";

function filterQuery(f: MarketplaceFilters) {
  return {
    categories: f.categories?.length ? f.categories : undefined,
    min_price: f.min_price || undefined,
    max_price: f.max_price || undefined,
    min_rating: f.min_rating || undefined,
    chain: f.chain || undefined,
    funded: f.funded || undefined,
  };
}

export function useMarketplaceAgents(
  filters: MarketplaceFilters,
  sort: MarketplaceSort,
  page: number,
  pageSize = 12,
  enabled = true,
  q = ""
) {
  const params = {
    ...filterQuery(filters),
    sort,
    page,
    page_size: pageSize,
    ...(q.trim() ? { q: q.trim() } : {}),
  };
  return useQuery({
    queryKey: keys.agents(params),
    queryFn: () => unwrap(api.GET("/api/marketplace/agents", { params: { query: params } })),
    placeholderData: keepPreviousData,
    enabled,
  });
}

/** Ranked semantic search with match reasons: signed-in users only (it costs model calls). */
export function useMarketplaceSearch(q: string, filters: MarketplaceFilters, enabled = true) {
  const params = { ...filterQuery(filters), q, limit: 30 };
  return useQuery({
    queryKey: keys.search(params),
    queryFn: () => unwrap(api.GET("/api/marketplace/search", { params: { query: params } })),
    placeholderData: keepPreviousData,
    enabled: enabled && q.trim().length > 0,
  });
}

export function useCategories() {
  return useQuery({
    queryKey: keys.categories,
    queryFn: () => unwrap(api.GET("/api/marketplace/categories")),
    staleTime: 10 * 60_000,
  });
}

export function useMarketplaceAgent(id: string) {
  const status = useSession((s) => s.status);
  return useQuery({
    // Signed-in callers learn whether they own it, so the key follows the session.
    queryKey: [...keys.agent(id), status === "authenticated"],
    queryFn: () =>
      unwrap(api.GET("/api/marketplace/agents/{agent_id}", { params: { path: { agent_id: id } } })),
    enabled: status !== "loading",
  });
}

export function useAgentReviews(id: string, page: number, pageSize = 10) {
  return useQuery({
    queryKey: keys.reviews(id, page),
    queryFn: () =>
      unwrap(
        api.GET("/api/marketplace/agents/{agent_id}/reviews", {
          params: { path: { agent_id: id }, query: { page, page_size: pageSize } },
        })
      ),
    placeholderData: keepPreviousData,
  });
}

// ── Sessions, jobs and invoices (Phase 14) ──────────────────────────────────

export function useSessionsList(page: number, pageSize = 20, phase?: string) {
  const params = { page, pageSize, phase: phase || undefined };
  return useQuery({
    queryKey: keys.sessionList(params),
    queryFn: () =>
      unwrap(
        api.GET("/api/sessions", {
          params: {
            query: params as {
              page: number;
              pageSize: number;
              phase?: "STARTED" | "CONNECTED" | "IN_JOB" | "CLOSED";
            },
          },
        })
      ),
    enabled: useSignedIn(),
    placeholderData: keepPreviousData,
  });
}

export function useSessionDetail(id: string) {
  return useQuery({
    queryKey: keys.session(id),
    queryFn: () =>
      unwrap(api.GET("/api/sessions/{session_id}", { params: { path: { session_id: id } } })),
    enabled: useSignedIn(),
  });
}

export function useStartSession() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { initialPrompt?: string; agentId?: string }) =>
      unwrap(api.POST("/api/sessions", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.sessions }),
  });
}

export function useCloseSession(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/sessions/{session_id}/close", { params: { path: { session_id: id } } })
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.sessions }),
  });
}

const job = (id: string) => ({ params: { path: { job_id: id } } });

export function useJobActions() {
  return {
    accept: (id: string) => unwrap(api.POST("/api/jobs/{job_id}/accept", job(id))),
    cancel: (id: string, reason: string) =>
      unwrap(api.POST("/api/jobs/{job_id}/cancel", { ...job(id), body: { reason } })),
    dispute: (
      id: string,
      body: {
        reason: "NOT_DELIVERED" | "WRONG_RESULT" | "POOR_QUALITY" | "OTHER";
        description: string;
        evidence: Record<string, unknown>;
      }
    ) => unwrap(api.POST("/api/jobs/{job_id}/disputes", { ...job(id), body })),
    draftReview: (id: string) => unwrap(api.POST("/api/jobs/{job_id}/review/draft", job(id))),
    review: (id: string, body: { rating: number; comment?: string | null }) =>
      unwrap(api.POST("/api/jobs/{job_id}/review", { ...job(id), body })),
  };
}

const invoice = (id: string) => ({ params: { path: { invoice_id: id } } });

export function useInvoiceActions() {
  return {
    pay: (id: string) => unwrap(api.POST("/api/invoices/{invoice_id}/pay", invoice(id))),
    hint: (id: string, txHash?: string) =>
      unwrap(
        api.POST("/api/invoices/{invoice_id}/payment-hint", {
          ...invoice(id),
          body: txHash ? { tx_hash: txHash } : null,
        })
      ),
    paymentRequest: (id: string, address?: string) =>
      unwrap(
        api.GET("/api/invoices/{invoice_id}/payment-request", {
          params: { path: { invoice_id: id }, query: { address: address ?? null } },
        })
      ),
    refundAddress: (id: string, address: string) =>
      unwrap(
        api.PUT("/api/invoices/{invoice_id}/refund-address", { ...invoice(id), body: { address } })
      ),
  };
}

export function useSessionActions(sessionId: string) {
  const path = { params: { path: { session_id: sessionId } } };
  return {
    answerInput: (requestId: string, values: Record<string, unknown>) =>
      unwrap(
        api.POST("/api/sessions/{session_id}/inputs/{request_id}", {
          params: { path: { session_id: sessionId, request_id: requestId } },
          body: { values },
        })
      ),
    choosePaymentChain: (chain: string) =>
      unwrap(api.PUT("/api/sessions/{session_id}/payment-chain", { ...path, body: { chain } })),
  };
}

export function walletConnect() {
  return {
    challenge: (chain: "ARC" | "SOLANA" | "STELLAR", address: string) =>
      unwrap(api.POST("/api/wallets/connect/challenge", { body: { chain, address } })),
    verify: (chain: "ARC" | "SOLANA" | "STELLAR", address: string, signature: string) =>
      unwrap(api.POST("/api/wallets/connect/verify", { body: { chain, address, signature } })),
  };
}

// ── Jobs, payments, analytics and wallets (Phase 15) ────────────────────────

type Q<P extends keyof paths, M extends "get" | "post"> = paths[P][M] extends {
  parameters: { query?: infer T };
}
  ? NonNullable<T>
  : never;

export type JobsQuery = Q<"/api/jobs", "get">;
export type InvoicesQuery = Q<"/api/invoices", "get">;
export type AnalyticsQuery = Q<"/api/me/analytics", "get">;
export type WalletHistoryQuery = Q<"/api/wallets/platform/{wallet_id}/transactions", "get">;

/** Drop empty values so the query key and URL only carry what's set. */
function compact<T extends object>(params: T): T {
  return Object.fromEntries(
    Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")
  ) as T;
}

export function useJobsList(params: JobsQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.jobList(query),
    queryFn: () => unwrap(api.GET("/api/jobs", { params: { query } })),
    enabled: useSignedIn(),
    placeholderData: keepPreviousData,
  });
}

export type JobDetail = components["schemas"]["JobDetailRead"];

/** One job; `poll` says how often to re-fetch given the latest data (false: don't). */
export function useJobDetail(id: string, poll?: (job: JobDetail | undefined) => number | false) {
  return useQuery({
    queryKey: keys.job(id),
    queryFn: () => unwrap(api.GET("/api/jobs/{job_id}", job(id))),
    enabled: useSignedIn(),
    refetchInterval: poll ? (query) => poll(query.state.data) : false,
  });
}

export function useJobFeed(
  sessionId: string | undefined,
  jobId: string,
  refetchInterval?: number | false
) {
  return useQuery({
    queryKey: keys.jobFeed(sessionId ?? "", jobId),
    queryFn: () =>
      unwrap(
        api.GET("/api/sessions/{session_id}/feed", {
          params: { path: { session_id: sessionId! }, query: { jobId, limit: 500 } },
        })
      ),
    enabled: useSignedIn() && !!sessionId,
    refetchInterval,
  });
}

export function useWithdrawDispute() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (disputeId: string) =>
      unwrap(
        api.POST("/api/disputes/{dispute_id}/withdraw", {
          params: { path: { dispute_id: disputeId } },
        })
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.jobs }),
  });
}

export function useInvoicesList(params: InvoicesQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.invoiceList(query),
    queryFn: () => unwrap(api.GET("/api/invoices", { params: { query } })),
    enabled: useSignedIn(),
    placeholderData: keepPreviousData,
  });
}

/** One invoice; with `pollMs`, re-fetched while it can still be paid. */
export function useInvoiceDetail(id: string | null, pollMs?: number) {
  return useQuery({
    queryKey: keys.invoice(id ?? ""),
    queryFn: () => unwrap(api.GET("/api/invoices/{invoice_id}", invoice(id!))),
    enabled: useSignedIn() && !!id,
    refetchInterval: (query) =>
      pollMs && ["PENDING", "PARTIALLY_PAID"].includes(query.state.data?.status ?? "")
        ? pollMs
        : false,
  });
}

export function useAnalytics(params: AnalyticsQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.analytics(query),
    queryFn: () => unwrap(api.GET("/api/me/analytics", { params: { query } })),
    enabled: useSignedIn(),
    placeholderData: keepPreviousData,
  });
}

export function useWallets(refetchInterval?: number | false) {
  return useQuery({
    queryKey: keys.wallets,
    queryFn: () => unwrap(api.GET("/api/wallets")),
    enabled: useSignedIn(),
    refetchInterval,
  });
}

const wallet = (id: string) => ({ params: { path: { wallet_id: id } } });

export function useWalletHistory(id: string | undefined, params: WalletHistoryQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.walletHistory(id ?? "", query),
    queryFn: () =>
      unwrap(
        api.GET("/api/wallets/platform/{wallet_id}/transactions", {
          params: { path: { wallet_id: id! }, query },
        })
      ),
    enabled: useSignedIn() && !!id,
    placeholderData: keepPreviousData,
  });
}

export function useWalletActions() {
  const client = useQueryClient();
  const refreshAll = () => client.invalidateQueries({ queryKey: keys.wallets });
  return {
    create: async (chain: "ARC" | "SOLANA" | "STELLAR") => {
      const created = await unwrap(api.POST("/api/wallets/platform", { body: { chain } }));
      await refreshAll();
      return created;
    },
    refresh: async (id: string) => {
      const fresh = await unwrap(api.POST("/api/wallets/platform/{wallet_id}/refresh", wallet(id)));
      await refreshAll();
      return fresh;
    },
    check: (id: string, toAddress?: string) =>
      unwrap(
        api.POST("/api/wallets/platform/{wallet_id}/withdraw/check", {
          ...wallet(id),
          body: { toAddress: toAddress || null },
        })
      ),
    withdraw: async (id: string, body: { toAddress: string; amount: string; toRef?: string }) => {
      const transfer = await unwrap(
        api.POST("/api/wallets/platform/{wallet_id}/withdraw", {
          ...wallet(id),
          body: { ...body, toRef: body.toRef || null },
        })
      );
      await refreshAll();
      return transfer;
    },
    disconnect: async (connectedId: string) => {
      await unwrap(
        api.DELETE("/api/wallets/connect/{connected_id}", {
          params: { path: { connected_id: connectedId } },
        })
      );
      await refreshAll();
    },
    refreshAll,
  };
}

/** LOCAL and DEMO only (D-70): 404 elsewhere. */
export function simulator() {
  return {
    deposit: (body: {
      chain: "ARC" | "SOLANA" | "STELLAR";
      to_address: string;
      to_ref?: string;
      amount: string;
      from_address?: string | null;
      scenario?: string | null;
    }) =>
      unwrap(
        api.POST("/api/dev/simulate/deposit", { body: { token: "USDC", to_ref: "", ...body } })
      ),
    fund: (body: {
      chain: "ARC" | "SOLANA" | "STELLAR";
      address: string;
      token: "USDC" | "SOL" | "XLM";
      amount: string;
    }) => unwrap(api.POST("/api/dev/simulate/fund", { body })),
    trustline: (address: string) =>
      unwrap(
        api.POST("/api/dev/simulate/trustline", {
          body: { chain: "STELLAR", address, token: "USDC" },
        })
      ),
  };
}
