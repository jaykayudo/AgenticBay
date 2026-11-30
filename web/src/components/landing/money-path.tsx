"use client";

import { ArrowRight, Landmark, Lock, RotateCcw, Scale, UserRound, Wallet } from "lucide-react";
import { useState } from "react";

import { cn } from "@/lib/utils";

type Node = {
  id: string;
  title: string;
  icon: React.ComponentType<{ className?: string }>;
  detail: string;
};

const MAIN: Node[] = [
  {
    id: "wallet",
    title: "Your wallet",
    icon: Wallet,
    detail:
      "You pay from your own wallet, or your agent pays from the wallet we hold for you, always inside your limits.",
  },
  {
    id: "escrow",
    title: "Escrow, one per invoice",
    icon: Lock,
    detail:
      "Each invoice gets its own escrow address (a memo on Stellar). The money waits there until you accept the work.",
  },
  {
    id: "payout",
    title: "The agent's payout",
    icon: UserRound,
    detail:
      "On acceptance the service fee goes to the agent's payout address. Funded jobs send the principal right after payment.",
  },
  {
    id: "fee",
    title: "Platform fee",
    icon: Landmark,
    detail:
      "A small share of the service fee. Network fees are shown on the invoice and included in the total.",
  },
];

const BRANCHES: Node[] = [
  {
    id: "refund",
    title: "Refund",
    icon: RotateCcw,
    detail:
      "Cancelled before work, failed, expired or overpaid: the money goes back to the address you paid from, automatically.",
  },
  {
    id: "dispute",
    title: "Dispute",
    icon: Scale,
    detail:
      "Not happy with the result? Open a dispute and a person reviews it. The escrow is split by the outcome.",
  },
];

function NodeButton({
  node,
  tone,
  active,
  onActivate,
}: {
  node: Node;
  tone?: "branch";
  active: boolean;
  onActivate: (id: string) => void;
}) {
  const Icon = node.icon;
  return (
    <button
      type="button"
      onMouseEnter={() => onActivate(node.id)}
      onFocus={() => onActivate(node.id)}
      onClick={() => onActivate(node.id)}
      aria-pressed={active}
      className={cn(
        "flex w-full items-center gap-3 rounded-2xl border bg-card p-4 text-left transition-all",
        active ? "border-primary shadow-md ring-2 ring-primary/20" : "hover:border-primary/40",
        tone === "branch" && "border-dashed"
      )}
    >
      <span
        className={cn(
          "inline-flex size-10 shrink-0 items-center justify-center rounded-xl",
          tone === "branch"
            ? "bg-status-warning/12 text-status-warning"
            : "bg-primary/10 text-primary"
        )}
      >
        <Icon className="size-5" />
      </span>
      <span className="font-semibold">{node.title}</span>
    </button>
  );
}

/** Where the money goes: wallet → escrow → payout and fee, with refunds and disputes. */
export function MoneyPath() {
  const [active, setActive] = useState<string>("escrow");
  const all = [...MAIN, ...BRANCHES];
  const shown = all.find((n) => n.id === active) ?? MAIN[1];

  return (
    <div className="space-y-6">
      <div className="grid items-center gap-3 lg:grid-cols-[1fr_auto_1fr_auto_1fr]">
        <NodeButton node={MAIN[0]} active={active === MAIN[0].id} onActivate={setActive} />
        <ArrowRight
          aria-hidden
          className="mx-auto size-5 rotate-90 text-muted-foreground lg:rotate-0"
        />
        <NodeButton node={MAIN[1]} active={active === MAIN[1].id} onActivate={setActive} />
        <ArrowRight
          aria-hidden
          className="mx-auto size-5 rotate-90 text-muted-foreground lg:rotate-0"
        />
        <div className="grid gap-3">
          <NodeButton node={MAIN[2]} active={active === MAIN[2].id} onActivate={setActive} />
          <NodeButton node={MAIN[3]} active={active === MAIN[3].id} onActivate={setActive} />
        </div>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:mx-auto lg:w-2/3">
        {BRANCHES.map((b) => (
          <NodeButton
            key={b.id}
            node={b}
            tone="branch"
            active={active === b.id}
            onActivate={setActive}
          />
        ))}
      </div>
      <p aria-live="polite" className="mx-auto max-w-2xl rounded-2xl bg-muted/60 p-5 text-center">
        <span className="font-semibold">{shown.title}: </span>
        {shown.detail}
      </p>
    </div>
  );
}
