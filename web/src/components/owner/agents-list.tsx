"use client";

import { Check, Plus, X } from "lucide-react";
import Link from "next/link";

import { successPercent } from "@/components/agents/format";
import {
  Avatar,
  ChainLogo,
  ErrorState,
  Money,
  PageHeader,
  Skeleton,
  StatusBadge,
  chainName,
} from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { type OwnerAgentCard, useOwnerAgents } from "@/lib/api/owner";

import { HealthDot, TierBadge } from "./common";
import { FirstAgent } from "./overview";

/** The owner's agents as horizontal cards (research 26). */
export function AgentsList() {
  const agents = useOwnerAgents();
  if (agents.isSuccess && agents.data.length === 0) return <FirstAgent title="Agents" />;
  return (
    <div className="space-y-6">
      <PageHeader
        title="Agents"
        description="Your listed agents: status, health, payouts and how they're doing."
        actions={
          <Link href="/agent-dashboard/agents/new" className={buttonVariants()}>
            <Plus /> Submit agent
          </Link>
        }
      />
      {agents.isPending ? (
        <Skeleton className="h-40 rounded-xl" />
      ) : agents.isError ? (
        <ErrorState message={errorMessage(agents.error)} onRetry={() => agents.refetch()} />
      ) : (
        <ul className="space-y-3" aria-label="Your agents">
          {agents.data.map((agent) => (
            <AgentCard key={agent.id} agent={agent} />
          ))}
        </ul>
      )}
    </div>
  );
}

function AgentCard({ agent }: { agent: OwnerAgentCard }) {
  const href = `/agent-dashboard/agents/${agent.id}`;
  return (
    <li
      data-agent={agent.id}
      className="flex flex-col gap-4 rounded-xl border bg-card p-4 md:flex-row md:items-center"
    >
      <div className="flex min-w-0 flex-1 gap-3">
        <Avatar name={agent.name} src={agent.profileImageUrl} size={44} />
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Link href={href} className="font-display text-lg font-semibold hover:underline">
              {agent.name}
            </Link>
            <span className="font-mono text-xs text-muted-foreground">{agent.slug}</span>
            <StatusBadge kind="agent" status={agent.status} />
            <TierBadge tier={agent.tier} />
            {agent.pendingTierReview ? <StatusBadge kind="tierReview" status="PENDING" /> : null}
          </div>
          <p className="truncate text-sm text-muted-foreground">{agent.description}</p>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <HealthDot
              status={agent.lastHealthStatus}
              checkedAt={agent.lastHealthCheckAt}
              failures={agent.consecutiveHealthFailures}
            />
            <span className="flex items-center gap-2" aria-label="Payout addresses">
              {agent.payout.length === 0 ? (
                <span className="text-xs text-status-warning">No payout address</span>
              ) : (
                agent.payout.map((p) => (
                  <span
                    key={p.chain}
                    className="inline-flex items-center gap-0.5 text-xs"
                    title={
                      p.ready
                        ? `${chainName(p.chain)}: ready`
                        : `${chainName(p.chain)}: ${p.detail ?? "not ready"}`
                    }
                  >
                    <ChainLogo chain={p.chain} size={16} />
                    {p.ready ? (
                      <Check className="size-3 text-status-success" aria-label="ready" />
                    ) : (
                      <X className="size-3 text-status-danger" aria-label="not ready" />
                    )}
                  </span>
                ))
              )}
            </span>
          </div>
        </div>
      </div>
      <dl className="grid grid-cols-4 gap-4 text-sm md:w-[26rem]">
        <Stat label="Jobs" value={String(agent.totalJobs)} />
        <Stat label="Success" value={`${Math.round(successPercent(agent.successRate))}%`} />
        <Stat
          label="Rating"
          value={Number(agent.avgRating) ? Number(agent.avgRating).toFixed(1) : "—"}
        />
        <Stat label="Earned" value={<Money amount={agent.totalEarned} token="USDC" />} />
      </dl>
      <Link
        href={href}
        className={buttonVariants({ variant: "outline", size: "sm" })}
        aria-label={`View ${agent.name}`}
      >
        View
      </Link>
    </li>
  );
}

function Stat({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="font-medium">{value}</dd>
    </div>
  );
}
