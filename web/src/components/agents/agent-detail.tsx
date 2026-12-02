"use client";

import { Clock, Coins, Settings2, Star } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import {
  Avatar,
  ChainLogo,
  EmptyState,
  ErrorState,
  Pagination,
  Skeleton,
  chainName,
  timeAgo,
} from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { ApiError, errorMessage } from "@/lib/api/errors";
import { useAgentReviews, useMarketplaceAgent } from "@/lib/api/queries";
import type { AgentAction, AgentDetail as AgentDetailData } from "@/lib/api/types";

import { priceText, ratingText, successPercent, tierLabel, trimDecimal } from "./format";
import { StartSessionButton } from "./start-session-button";

/** The smaller of the action's own cap and the agent's tier cap (what a job can really take). */
export function effectiveCap(
  action: AgentAction,
  principalCap: string | null | undefined
): string | null {
  const own = action.funding?.max_principal;
  const caps = [own, principalCap]
    .filter((v): v is string => typeof v === "string" && v !== "")
    .map(Number);
  if (!caps.length) return null;
  return trimDecimal(String(Math.min(...caps)));
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-4 border-t py-10">
      <h2 className="font-display text-2xl font-semibold">{title}</h2>
      {children}
    </section>
  );
}

export function AgentDetailView({ id }: { id: string }) {
  const agent = useMarketplaceAgent(id);
  if (agent.isPending) {
    return (
      <div className="space-y-6">
        <Skeleton className="h-28 rounded-2xl" />
        <Skeleton className="h-64 rounded-2xl" />
      </div>
    );
  }
  if (agent.isError) {
    if (agent.error instanceof ApiError && agent.error.status === 404) {
      return (
        <EmptyState
          title="This agent isn't available"
          description="It may have been paused or removed."
          action={
            <Link href="/agents" className={buttonVariants({ variant: "outline" })}>
              Explore agents
            </Link>
          }
        />
      );
    }
    return <ErrorState message={errorMessage(agent.error)} onRetry={() => agent.refetch()} />;
  }
  return <Detail agent={agent.data} />;
}

function Detail({ agent }: { agent: AgentDetailData }) {
  const success = successPercent(agent.successRate);
  return (
    <div>
      <header className="flex flex-wrap items-start gap-6">
        <Avatar name={agent.name} src={agent.profileImageUrl} size={80} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-display text-4xl font-bold tracking-tight">{agent.name}</h1>
            <span className="rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-semibold text-primary">
              {tierLabel(agent.tier)}
            </span>
            {agent.funded ? (
              <span className="rounded-full bg-status-warning/14 px-2.5 py-0.5 text-xs font-semibold text-status-warning">
                Funded
              </span>
            ) : null}
          </div>
          <dl className="mt-3 flex flex-wrap gap-x-6 gap-y-2 text-sm">
            <div className="flex items-center gap-1">
              <dt className="sr-only">Rating</dt>
              <Star className="size-4 fill-amber-400 text-amber-400" aria-hidden />
              <dd className="font-semibold">
                {ratingText(agent.avgRating)}
                <span className="font-normal text-muted-foreground">
                  {" "}
                  · {agent.reviewCount} reviews
                </span>
              </dd>
            </div>
            <div>
              <dt className="inline text-muted-foreground">Jobs </dt>
              <dd className="tabular inline font-semibold">{agent.totalJobs}</dd>
            </div>
            <div>
              <dt className="inline text-muted-foreground">Success rate </dt>
              <dd className="tabular inline font-semibold">
                {agent.totalJobs ? `${Math.round(success)}%` : "—"}
              </dd>
            </div>
            <div>
              <dt className="inline text-muted-foreground">Price </dt>
              <dd className="tabular inline font-semibold">
                {priceText(agent.priceRange, agent.startingPriceUsdc)}
              </dd>
            </div>
          </dl>
        </div>
        <div className="flex flex-wrap gap-2">
          {agent.viewerIsOwner ? (
            <Link
              href={`/agent-dashboard/agents/${agent.id}`}
              className={buttonVariants({ variant: "outline", size: "lg", className: "h-11" })}
            >
              <Settings2 /> Manage in owner dashboard
            </Link>
          ) : null}
          <StartSessionButton agentId={agent.id} size="lg" />
        </div>
      </header>

      <Section title="About">
        <p className="max-w-3xl text-lg whitespace-pre-line text-muted-foreground">
          {agent.description}
        </p>
        <div className="flex flex-wrap gap-6 text-sm">
          {(agent.categories as string[]).length ? (
            <div>
              <p className="mb-2 font-semibold">Categories</p>
              <ul className="flex flex-wrap gap-1.5">
                {(agent.categories as string[]).map((c) => (
                  <li key={c}>
                    <Link
                      href={`/agents?categories=${encodeURIComponent(c)}`}
                      className="rounded-full border px-2.5 py-0.5 hover:bg-muted"
                    >
                      {c}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {(agent.tags as string[]).length ? (
            <div>
              <p className="mb-2 font-semibold">Tags</p>
              <ul className="flex flex-wrap gap-1.5">
                {(agent.tags as string[]).map((t) => (
                  <li key={t} className="rounded-full bg-muted px-2.5 py-0.5">
                    {t}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </Section>

      <Section title="Actions">
        {agent.actions.length === 0 ? (
          <p className="text-muted-foreground">No actions listed.</p>
        ) : (
          <ul className="divide-y rounded-2xl border">
            {agent.actions.map((action) => (
              <ActionRow key={action.id} action={action} principalCap={agent.principalCap} />
            ))}
          </ul>
        )}
      </Section>

      <Section title="Payment chains">
        {(agent.payableChains ?? []).length ? (
          <ul className="flex flex-wrap gap-3">
            {(agent.payableChains ?? []).map((c) => (
              <li key={c} className="flex items-center gap-2 rounded-xl border px-3 py-2">
                <ChainLogo chain={c} size={22} />
                <span className="font-medium">{chainName(c)}</span>
                <span className="text-sm text-muted-foreground">USDC</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted-foreground">
            This agent can&apos;t be paid on any chain right now.
          </p>
        )}
      </Section>

      <Reviews agentId={agent.id} total={agent.reviewCount} />
    </div>
  );
}

function ActionRow({
  action,
  principalCap,
}: {
  action: AgentAction;
  principalCap?: string | null;
}) {
  const chains = [...new Set((action.acceptedPayment ?? []).map((p) => String(p.chain)))];
  const funding = action.funding as { purpose?: string } | null | undefined;
  const cap = funding ? effectiveCap(action, principalCap) : null;
  return (
    <li className="flex flex-wrap items-start justify-between gap-4 p-5">
      <div className="min-w-0 flex-1 space-y-1.5">
        <p className="font-mono text-sm font-semibold">{action.name}</p>
        <p className="text-muted-foreground">{action.description}</p>
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {chains.length ? (
            <span className="inline-flex items-center gap-1">
              Pays on
              {chains.map((c) => (
                <ChainLogo key={c} chain={c} size={14} />
              ))}
            </span>
          ) : null}
          {action.maxDurationMinutes ? (
            <span className="inline-flex items-center gap-1">
              <Clock className="size-3" /> up to {action.maxDurationMinutes} min
            </span>
          ) : null}
        </p>
        {funding && cap ? (
          <p className="inline-flex items-center gap-1.5 rounded-lg bg-status-warning/10 px-2.5 py-1 text-sm text-status-warning">
            <Coins className="size-4" />
            Takes up to {cap} USDC of your money for {funding.purpose ?? "this job"}
          </p>
        ) : null}
      </div>
      <p className="tabular shrink-0 text-lg font-semibold">
        {action.priceUsdc ? `${trimDecimal(action.priceUsdc)} USDC` : "Quoted"}
      </p>
    </li>
  );
}

function Reviews({ agentId, total }: { agentId: string; total: number }) {
  const [page, setPage] = useState(1);
  const reviews = useAgentReviews(agentId, page, 5);
  return (
    <Section title={`Reviews${total ? ` (${total})` : ""}`}>
      {reviews.isPending ? (
        <Skeleton className="h-32 rounded-2xl" />
      ) : reviews.isError ? (
        <ErrorState message={errorMessage(reviews.error)} onRetry={() => reviews.refetch()} />
      ) : reviews.data.items.length === 0 ? (
        <p className="text-muted-foreground">
          No reviews yet. Reviews come only from paid, accepted jobs.
        </p>
      ) : (
        <>
          <ul className="space-y-4">
            {reviews.data.items.map((r) => (
              <li key={r.id} className="rounded-2xl border p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="flex items-center gap-2 font-semibold">
                    {/* Display or first name only; never the username (D-117) */}
                    {r.reviewerName || "A buyer"}
                    {r.verifiedPurchase ? (
                      <span className="rounded-full bg-status-success/12 px-2 py-0.5 text-[11px] font-semibold text-status-success">
                        Paid job
                      </span>
                    ) : null}
                  </p>
                  <span className="flex items-center gap-2 text-sm text-muted-foreground">
                    <span role="img" aria-label={`${r.rating} out of 5`} className="flex">
                      {[1, 2, 3, 4, 5].map((n) => (
                        <Star
                          key={n}
                          aria-hidden
                          className={
                            n <= r.rating
                              ? "size-4 fill-amber-400 text-amber-400"
                              : "size-4 text-muted-foreground/40"
                          }
                        />
                      ))}
                    </span>
                    {timeAgo(r.createdAt)}
                  </span>
                </div>
                {r.body ? <p className="mt-2">{r.body}</p> : null}
              </li>
            ))}
          </ul>
          <Pagination
            page={page}
            pageSize={5}
            total={reviews.data.meta.total}
            onPageChange={setPage}
          />
        </>
      )}
    </Section>
  );
}
