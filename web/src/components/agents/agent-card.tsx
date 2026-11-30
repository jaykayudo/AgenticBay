import { Star } from "lucide-react";
import Link from "next/link";

import { Avatar, ChainLogo } from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import type { AgentCard as AgentCardData } from "@/lib/api/types";

import { priceText, ratingText, successPercent, tierLabel } from "./format";
import { StartSessionButton } from "./start-session-button";

/** One agent in the directory grid (research 21, "Agent card"). */
export function AgentCard({ agent, reason }: { agent: AgentCardData; reason?: string }) {
  const success = successPercent(agent.successRate);
  const categories = (agent.categories as string[]).slice(0, 3);
  return (
    <article
      className="flex h-full flex-col rounded-2xl border bg-card p-5 transition-shadow hover:shadow-md"
      data-agent-card={agent.id}
    >
      <header className="flex items-start gap-3">
        <Avatar name={agent.name} src={agent.profileImageUrl} size={44} />
        <div className="min-w-0 flex-1">
          <h3 className="truncate font-display text-lg leading-tight font-semibold">
            <Link href={`/agents/${agent.id}`} className="hover:underline">
              {agent.name}
            </Link>
          </h3>
          <p className="mt-1 flex flex-wrap items-center gap-1.5">
            <span className="rounded-full bg-primary/10 px-2 py-0.5 text-[11px] font-semibold text-primary">
              {tierLabel(agent.tier)}
            </span>
            {agent.funded ? (
              <span className="rounded-full bg-status-warning/14 px-2 py-0.5 text-[11px] font-semibold text-status-warning">
                Funded
              </span>
            ) : null}
          </p>
        </div>
      </header>

      <p className="mt-3 line-clamp-2 text-sm text-muted-foreground">
        {reason || agent.description}
      </p>
      {categories.length ? (
        <ul className="mt-3 flex flex-wrap gap-1.5">
          {categories.map((c) => (
            <li key={c} className="rounded-full border px-2 py-0.5 text-xs">
              {c}
            </li>
          ))}
        </ul>
      ) : null}

      <dl className="mt-4 grid grid-cols-2 gap-3 text-sm">
        <div>
          <dt className="sr-only">Rating</dt>
          <dd className="flex items-center gap-1 font-medium">
            <Star className="size-4 fill-amber-400 text-amber-400" aria-hidden />
            {ratingText(agent.avgRating)}
            <span className="text-muted-foreground">· {agent.totalJobs} jobs</span>
          </dd>
        </div>
        <div>
          <dt className="sr-only">Price</dt>
          <dd className="tabular text-right font-medium">
            {priceText(agent.priceRange, agent.startingPriceUsdc)}
          </dd>
        </div>
        <div className="col-span-2">
          <dt className="flex justify-between text-xs text-muted-foreground">
            <span>Success rate</span>
            <span className="tabular">{agent.totalJobs ? `${Math.round(success)}%` : "—"}</span>
          </dt>
          <dd className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
            <div
              className="h-full rounded-full bg-status-success"
              style={{ width: `${success}%` }}
            />
          </dd>
        </div>
      </dl>

      <footer className="mt-auto flex items-center justify-between gap-2 pt-5">
        <span
          className="flex gap-1"
          aria-label={`Pays on ${(agent.payableChains ?? []).join(", ") || "no chain yet"}`}
        >
          {(agent.payableChains ?? []).map((c) => (
            <ChainLogo key={c} chain={c} size={18} />
          ))}
        </span>
        <span className="flex gap-2">
          <Link href={`/agents/${agent.id}`} className={buttonVariants({ variant: "outline" })}>
            View
          </Link>
          <StartSessionButton agentId={agent.id} />
        </span>
      </footer>
    </article>
  );
}
