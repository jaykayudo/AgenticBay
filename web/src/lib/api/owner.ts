"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";

import { useSession } from "@/lib/auth/session";

import { api, unwrap } from "./client";
import { keys } from "./keys";
import type { components, paths } from "./schema";

/** The agent owner's dashboard (Phase 16): queries and actions on the caller's agents. */

type S = components["schemas"];
export type OwnerAgentCard = S["OwnerAgentCard"];
export type AgentRead = S["AgentRead"];
export type OwnerJobDetail = S["OwnerJobDetail"];
export type OwnerInvoiceDetail = S["OwnerInvoiceDetail"];
export type PayoutAddress = S["PayoutAddressRead"];
export type TierReview = S["TierReviewRead"];
export type AgentSubmit = S["AgentSubmitRequest"];
export type AgentUpdate = S["AgentUpdateRequest"];

type Query<P extends keyof paths> = paths[P]["get"] extends { parameters: { query?: infer T } }
  ? NonNullable<T>
  : never;
export type OwnerJobsQuery = Query<"/api/owner/jobs">;
export type OwnerInvoicesQuery = Query<"/api/owner/invoices">;
export type OwnerOverviewQuery = Query<"/api/owner/overview">;
export type AgentAnalyticsQuery = Query<"/api/agents/{agent_id}/analytics">;

function useSignedIn(): boolean {
  return useSession((state) => state.status === "authenticated");
}

function compact<T extends object>(params: T): T {
  return Object.fromEntries(
    Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")
  ) as T;
}

const agentPath = (id: string) => ({ params: { path: { agent_id: id } } });

export function useOwnerAgents() {
  return useQuery({
    queryKey: keys.ownerAgents,
    queryFn: () => unwrap(api.GET("/api/owner/agents")),
    enabled: useSignedIn(),
  });
}

/**
 * The owner's agent with its actions. The endpoint gives its owner the full listing
 * (others get a public view of live agents only); the key is only shown when issued.
 */
export function useOwnerAgent(id: string) {
  return useQuery({
    queryKey: keys.ownerAgent(id),
    queryFn: async () =>
      (await unwrap(api.GET("/api/agents/{agent_id}", agentPath(id)))) as AgentRead,
    enabled: useSignedIn() && !!id,
  });
}

export function useOwnerOverview(params: OwnerOverviewQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.ownerOverview(query),
    queryFn: () => unwrap(api.GET("/api/owner/overview", { params: { query } })),
    enabled: useSignedIn(),
    placeholderData: keepPreviousData,
  });
}

export function useAgentAnalytics(id: string, params: AgentAnalyticsQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.agentAnalytics(id, query),
    queryFn: () =>
      unwrap(
        api.GET("/api/agents/{agent_id}/analytics", {
          params: { path: { agent_id: id }, query },
        })
      ),
    enabled: useSignedIn() && !!id,
    placeholderData: keepPreviousData,
  });
}

export function usePayoutAddresses(id: string) {
  return useQuery({
    queryKey: keys.payoutAddresses(id),
    queryFn: () => unwrap(api.GET("/api/agents/{agent_id}/payout-addresses", agentPath(id))),
    enabled: useSignedIn() && !!id,
  });
}

export function usePayouts(id: string) {
  return useQuery({
    queryKey: keys.payouts(id),
    queryFn: () => unwrap(api.GET("/api/agents/{agent_id}/payouts", agentPath(id))),
    enabled: useSignedIn() && !!id,
  });
}

export function useTierReview(id: string) {
  return useQuery({
    queryKey: keys.tierReview(id),
    queryFn: () => unwrap(api.GET("/api/agents/{agent_id}/tier-review", agentPath(id))),
    enabled: useSignedIn() && !!id,
  });
}

export function useOwnerJobs(params: OwnerJobsQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.ownerJobs(query),
    queryFn: () => unwrap(api.GET("/api/owner/jobs", { params: { query } })),
    enabled: useSignedIn(),
    placeholderData: keepPreviousData,
  });
}

export function useOwnerJob(id: string) {
  return useQuery({
    queryKey: keys.ownerJob(id),
    queryFn: () =>
      unwrap(api.GET("/api/owner/jobs/{job_id}", { params: { path: { job_id: id } } })),
    enabled: useSignedIn() && !!id,
  });
}

export function useOwnerInvoices(params: OwnerInvoicesQuery) {
  const query = compact(params);
  return useQuery({
    queryKey: keys.ownerInvoices(query),
    queryFn: () => unwrap(api.GET("/api/owner/invoices", { params: { query } })),
    enabled: useSignedIn(),
    placeholderData: keepPreviousData,
  });
}

export function useOwnerInvoice(id: string | null) {
  return useQuery({
    queryKey: keys.ownerInvoice(id ?? ""),
    queryFn: () =>
      unwrap(
        api.GET("/api/owner/invoices/{invoice_id}", { params: { path: { invoice_id: id! } } })
      ),
    enabled: useSignedIn() && !!id,
  });
}

/** Every write on an agent; each refreshes the owner's cached reads. */
export function useAgentActions() {
  const client = useQueryClient();
  const done = async <T>(result: T): Promise<T> => {
    await client.invalidateQueries({ queryKey: keys.owner });
    return result;
  };
  return {
    validate: (baseUrl: string) => unwrap(api.POST("/api/agents/validate", { body: { baseUrl } })),
    submit: async (body: AgentSubmit) => done(await unwrap(api.POST("/api/agents", { body }))),
    verify: async (id: string) =>
      done(await unwrap(api.POST("/api/agents/{agent_id}/verify", agentPath(id)))),
    update: async (id: string, body: AgentUpdate) =>
      done(await unwrap(api.PATCH("/api/agents/{agent_id}", { ...agentPath(id), body }))),
    setStatus: async (id: string, status: "ACTIVE" | "PAUSED") =>
      done(
        await unwrap(
          api.PATCH("/api/agents/{agent_id}/status", { ...agentPath(id), body: { status } })
        )
      ),
    rotateKey: async (id: string) =>
      done(await unwrap(api.POST("/api/agents/{agent_id}/orchestrator-key/rotate", agentPath(id)))),
    remove: async (id: string) =>
      done(await unwrap(api.DELETE("/api/agents/{agent_id}", agentPath(id)))),
    refreshCapabilities: async (id: string) =>
      done(await unwrap(api.POST("/api/agents/{agent_id}/capabilities/refresh", agentPath(id)))),
    addPayout: async (id: string, chain: string, address: string, generatedInBrowser: boolean) =>
      done(
        await unwrap(
          api.POST("/api/agents/{agent_id}/payout-addresses", {
            ...agentPath(id),
            body: { chain, token: "USDC", address, generatedInBrowser },
          })
        )
      ),
    replacePayout: async (
      id: string,
      payoutId: string,
      address: string,
      generatedInBrowser: boolean
    ) =>
      done(
        await unwrap(
          api.PUT("/api/agents/{agent_id}/payout-addresses/{payout_id}", {
            params: { path: { agent_id: id, payout_id: payoutId } },
            body: { address, generatedInBrowser },
          })
        )
      ),
    removePayout: async (id: string, payoutId: string) =>
      done(
        await unwrap(
          api.DELETE("/api/agents/{agent_id}/payout-addresses/{payout_id}", {
            params: { path: { agent_id: id, payout_id: payoutId } },
          })
        )
      ),
    recheckPayout: async (id: string, payoutId: string) =>
      done(
        await unwrap(
          api.POST("/api/agents/{agent_id}/payout-addresses/{payout_id}/recheck", {
            params: { path: { agent_id: id, payout_id: payoutId } },
          })
        )
      ),
    recheckAll: async (id: string) =>
      done(
        await unwrap(api.POST("/api/agents/{agent_id}/payout-addresses/recheck", agentPath(id)))
      ),
    requestTier: async (
      id: string,
      body: { requestedTier: S["AgentTier"]; note: string; links: string[] }
    ) =>
      done(
        await unwrap(api.POST("/api/agents/{agent_id}/tier-review", { ...agentPath(id), body }))
      ),
    withdrawTier: async (id: string) =>
      done(await unwrap(api.DELETE("/api/agents/{agent_id}/tier-review", agentPath(id)))),
    replyToDispute: async (id: string, disputeId: string, text: string) =>
      done(
        await unwrap(
          api.POST("/api/agents/{agent_id}/disputes/{dispute_id}/response", {
            params: { path: { agent_id: id, dispute_id: disputeId } },
            body: { text },
          })
        )
      ),
  };
}
