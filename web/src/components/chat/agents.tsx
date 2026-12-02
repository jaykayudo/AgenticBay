import { Bot, Coins, Link2, Star } from "lucide-react";

import { Avatar, ChainLogo, Money, TxLink, chainName } from "@/components/kit";
import { cn } from "@/lib/utils";

import { SystemCard, priceLabel } from "./parts";
import type { FeedEventData } from "./types";

/** Search results: scrollable, view only (the user agent picks; research 23). */
export function SearchResults({ query, results, highlightId }: FeedEventData["search_results"]) {
  return (
    <SystemCard
      title={`${results.length} agents for “${query}”`}
      icon={<Bot className="size-4" />}
      data-card="search-results"
    >
      <ul className="max-h-80 space-y-2 overflow-y-auto pr-1">
        {results.map((agent) => (
          <li
            key={agent.id}
            data-agent={agent.id}
            className={cn(
              "flex items-start gap-3 rounded-xl border p-3 transition-colors",
              agent.id === highlightId && "border-primary bg-primary/5 ring-1 ring-primary/30"
            )}
          >
            <Avatar name={agent.name} src={agent.avatarUrl} size={36} />
            <div className="min-w-0 flex-1">
              <p className="flex flex-wrap items-center gap-2 font-medium">
                {agent.name}
                {agent.tier ? (
                  <span className="rounded-full bg-primary/10 px-1.5 text-[10px] font-semibold text-primary">
                    {agent.tier.replace("LEVEL_", "L")}
                  </span>
                ) : null}
              </p>
              <p className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                {agent.rating ? (
                  <span className="inline-flex items-center gap-1">
                    <Star className="size-3 fill-current text-amber-500" />
                    {agent.rating}
                  </span>
                ) : null}
                <span className="tabular">{priceLabel(agent.priceRange)}</span>
                <span className="inline-flex gap-1">
                  {(agent.chains ?? []).map((c) => (
                    <ChainLogo key={c} chain={c} size={14} />
                  ))}
                </span>
              </p>
              {agent.reason ? <p className="mt-1 text-xs">{agent.reason}</p> : null}
            </div>
          </li>
        ))}
      </ul>
    </SystemCard>
  );
}

/** The connected agent: what it does, its actions with prices and funding, its chains. */
export function AgentConnected({
  agent,
  actions,
  selectedAction,
}: FeedEventData["agent_connected"]) {
  return (
    <SystemCard
      title={`Connected to ${agent.name}`}
      icon={<Link2 className="size-4" />}
      aside={
        <span className="inline-flex gap-1">
          {(agent.chains ?? []).map((c) => (
            <ChainLogo key={c} chain={c} size={16} />
          ))}
        </span>
      }
      data-card="agent-connected"
    >
      <p className="text-muted-foreground">{agent.description}</p>
      <ul className="mt-3 divide-y rounded-xl border">
        {actions.map((action) => (
          <li
            key={action.name}
            data-action={action.name}
            className={cn(
              "flex items-start justify-between gap-3 px-3 py-2.5",
              action.name === selectedAction && "bg-primary/5"
            )}
          >
            <div className="min-w-0">
              <p className="font-mono text-xs font-semibold">
                {action.name === selectedAction ? (
                  <span className="mr-1 text-status-success">✓</span>
                ) : null}
                {action.name}
              </p>
              <p className="text-xs text-muted-foreground">{action.description}</p>
              {action.funding ? (
                <p className="mt-1 inline-flex items-center gap-1 text-xs text-status-warning">
                  <Coins className="size-3" />
                  Takes up to {action.funding.maxPrincipal} USDC of your money for{" "}
                  {action.funding.purpose}
                </p>
              ) : null}
            </div>
            <span className="tabular shrink-0 text-xs font-semibold">
              {action.price ? `${action.price} ${action.token ?? "USDC"}` : "Quoted"}
            </span>
          </li>
        ))}
      </ul>
    </SystemCard>
  );
}

/** Pick the chain to pay on (the agent accepts several). */
export function ChainChoice({
  chains,
  selected,
  onPick,
}: FeedEventData["chain_choice"] & { onPick?: (chain: string) => void }) {
  return (
    <SystemCard title="Which chain will you pay on?" data-card="chain-choice">
      <div className="flex flex-wrap gap-2">
        {chains.map((chain) => (
          <button
            key={chain}
            type="button"
            aria-pressed={chain === selected}
            disabled={Boolean(selected)}
            onClick={() => onPick?.(chain)}
            className="inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-sm hover:bg-muted disabled:cursor-default aria-pressed:border-primary aria-pressed:bg-primary/10"
          >
            <ChainLogo chain={chain} size={16} />
            {chainName(chain)}
          </button>
        ))}
      </div>
    </SystemCard>
  );
}

/** The service agent's progress and messages, relayed by the orchestrator. */
export function AgentOutput({ message, progress }: FeedEventData["agent_output"]) {
  return (
    <SystemCard data-card="agent-output">
      <p>{message}</p>
      {progress !== null && progress !== undefined ? (
        <div className="mt-2 flex items-center gap-3">
          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted">
            <div
              data-progress
              className="h-full rounded-full bg-primary transition-[width] duration-500"
              style={{ width: `${Math.round(progress * 100)}%` }}
            />
          </div>
          <span className="tabular text-xs text-muted-foreground">
            {Math.round(progress * 100)}%
          </span>
        </div>
      ) : null}
    </SystemCard>
  );
}

/** A funded job's principal reached the agent right after payment (Phase 10). */
export function PrincipalReleased({
  amount,
  token,
  agentName,
  networkFee,
  txHash,
  explorerTx,
}: FeedEventData["principal_released"]) {
  return (
    <SystemCard data-card="principal-released">
      <p>
        <Money amount={amount} token={token} className="font-semibold" /> reached {agentName} for
        this job ({networkFee} {token} network fee).
      </p>
      {txHash ? (
        <div className="mt-1">
          <TxLink txHash={txHash} template={explorerTx} />
        </div>
      ) : null}
    </SystemCard>
  );
}
