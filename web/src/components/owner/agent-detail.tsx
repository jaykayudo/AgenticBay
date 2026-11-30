"use client";

import { ExternalLink } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { Avatar, ErrorState, Modal, Skeleton, StatusBadge, toast } from "@/components/kit";
import { Button, buttonVariants } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { ApiError, errorMessage } from "@/lib/api/errors";
import {
  type AgentRead,
  useAgentActions,
  useOwnerAgent,
  useOwnerAgents,
  useTierReview,
} from "@/lib/api/owner";
import { cn } from "@/lib/utils";

import { ActionsTab } from "./agent-actions-tab";
import { DetailsTab } from "./agent-details-tab";
import { AgentOverviewTab } from "./agent-overview-tab";
import { SettingsTab } from "./agent-settings-tab";
import { WalletTab } from "./agent-wallet-tab";
import { TIERS, TierBadge, tierLabel } from "./common";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "details", label: "Details" },
  { id: "actions", label: "Actions" },
  { id: "wallet", label: "Wallet" },
  { id: "settings", label: "Settings" },
] as const;
type TabId = (typeof TABS)[number]["id"];

/** One of the owner's agents (research 26): header, then the tabs in `?tab=`. */
export function AgentDetail({ agentId }: { agentId: string }) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const agent = useOwnerAgent(agentId);
  const cards = useOwnerAgents();
  const tab = (TABS.find((t) => t.id === params.get("tab"))?.id ?? "overview") as TabId;
  const card = cards.data?.find((c) => c.id === agentId);

  if (agent.isError) {
    return agent.error instanceof ApiError && agent.error.status === 404 ? (
      <ErrorState message="This agent doesn't exist or isn't yours." />
    ) : (
      <ErrorState message={errorMessage(agent.error)} onRetry={() => agent.refetch()} />
    );
  }
  if (!agent.data || !cards.data) return <Skeleton className="h-64 rounded-xl" />;
  if (!card) return <ErrorState message="This agent doesn't exist or isn't yours." />;
  const data = agent.data;

  return (
    <div className="space-y-6">
      <Header agent={data} />
      <nav className="flex gap-1 overflow-x-auto border-b" role="tablist" aria-label="Agent">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => {
              const next = new URLSearchParams(params);
              if (t.id === "overview") next.delete("tab");
              else next.set("tab", t.id);
              router.replace(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
            }}
            className={cn(
              "-mb-px border-b-2 border-transparent px-3 py-2 text-sm font-medium text-muted-foreground hover:text-foreground",
              tab === t.id && "border-primary text-primary"
            )}
          >
            {t.label}
          </button>
        ))}
      </nav>
      <div role="tabpanel" aria-label={TABS.find((t) => t.id === tab)?.label}>
        {tab === "overview" ? <AgentOverviewTab agent={data} /> : null}
        {tab === "details" ? <DetailsTab agent={data} /> : null}
        {tab === "actions" ? <ActionsTab agent={data} principalCap={card.principalCap} /> : null}
        {tab === "wallet" ? <WalletTab agent={data} /> : null}
        {tab === "settings" ? <SettingsTab agent={data} /> : null}
      </div>
    </div>
  );
}

function Header({ agent }: { agent: AgentRead }) {
  const review = useTierReview(agent.id);
  const actions = useAgentActions();
  const [asking, setAsking] = useState(false);
  const pending = review.data?.status === "PENDING" ? review.data : null;
  return (
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div className="flex min-w-0 items-center gap-4">
        <Avatar name={agent.name} src={agent.profileImageUrl} size={56} />
        <div className="min-w-0 space-y-1">
          <p className="text-sm text-muted-foreground">
            <Link href="/agent-dashboard/agents" className="hover:underline">
              Agents
            </Link>{" "}
            / {agent.slug}
          </p>
          <h1 className="font-display text-3xl font-semibold">{agent.name}</h1>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge kind="agent" status={agent.status} />
            {agent.status === "ACTIVE" ? (
              <Link
                href={`/agents/${agent.id}`}
                className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
              >
                View public page <ExternalLink className="size-3" />
              </Link>
            ) : null}
          </div>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2" data-tier-area>
        {agent.status === "DRAFT" ? (
          <Link href={`/agent-dashboard/agents/new?agent=${agent.id}`} className={buttonVariants()}>
            Verify
          </Link>
        ) : agent.status === "PENDING" ? (
          <StatusBadge kind="agent" status="PENDING" />
        ) : (
          <>
            <TierBadge tier={agent.tier} />
            {pending ? (
              <>
                <StatusBadge kind="tierReview" status="PENDING" />
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={async () => {
                    try {
                      await actions.withdrawTier(agent.id);
                      toast.success("Tier review withdrawn");
                    } catch (err) {
                      toast.error(errorMessage(err));
                    }
                  }}
                >
                  Withdraw
                </Button>
              </>
            ) : agent.tier !== TIERS.at(-1) && agent.status !== "REJECTED" ? (
              <Button size="sm" variant="outline" onClick={() => setAsking(true)}>
                Request tier review
              </Button>
            ) : null}
          </>
        )}
      </div>
      {review.data?.status === "REJECTED" && !pending ? (
        <p className="w-full rounded-lg bg-muted/60 px-3 py-2 text-sm text-muted-foreground">
          Your last request ({tierLabel(review.data.requestedTier)}) wasn&apos;t approved
          {review.data.decisionNote ? `: ${review.data.decisionNote}` : "."}
        </p>
      ) : null}
      <TierReviewModal agent={agent} open={asking} onOpenChange={setAsking} />
    </header>
  );
}

function TierReviewModal({
  agent,
  open,
  onOpenChange,
}: {
  agent: AgentRead;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const actions = useAgentActions();
  const above = TIERS.filter((t) => Number(t.slice(-1)) > Number(agent.tier.slice(-1)));
  const [tier, setTier] = useState<string>(above[0] ?? "");
  const [note, setNote] = useState("");
  const [links, setLinks] = useState("");
  const [busy, setBusy] = useState(false);
  const list = links
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title="Request a tier review"
      description="Higher tiers can offer funded services with a larger principal cap. The team reviews your agent's record."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            disabled={busy || !tier || list.length > 5}
            onClick={async () => {
              setBusy(true);
              try {
                await actions.requestTier(agent.id, {
                  requestedTier: tier as (typeof TIERS)[number],
                  note,
                  links: list,
                });
                toast.success("Review requested");
                onOpenChange(false);
              } catch (err) {
                toast.error(errorMessage(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            Request review
          </Button>
        </>
      }
    >
      <div className="space-y-4 text-sm">
        <div className="space-y-1.5">
          <Label htmlFor="tier">Tier</Label>
          <select
            id="tier"
            value={tier}
            onChange={(e) => setTier(e.target.value)}
            className="h-9 w-full rounded-lg border bg-transparent px-2"
          >
            {above.map((t) => (
              <option key={t} value={t}>
                {tierLabel(t)}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="tier-note">Why (what it has done, for whom)</Label>
          <textarea
            id="tier-note"
            rows={4}
            maxLength={2000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            className="w-full rounded-lg border border-input bg-transparent px-2.5 py-1.5"
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="tier-links">Links (one per line, up to 5)</Label>
          <textarea
            id="tier-links"
            rows={3}
            value={links}
            onChange={(e) => setLinks(e.target.value)}
            className="w-full rounded-lg border border-input bg-transparent px-2.5 py-1.5 font-mono text-xs"
          />
          {list.length > 5 ? <p className="text-xs text-status-danger">At most 5 links.</p> : null}
        </div>
      </div>
    </Modal>
  );
}
