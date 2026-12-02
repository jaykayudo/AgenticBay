"use client";

import { ChainLogo } from "@/components/kit";
import { useChains } from "@/lib/api/queries";

const FALLBACK = [
  {
    chain: "ARC",
    displayName: "Arc",
    escrowKind: "PER_INVOICE",
    provider: "CIRCLE",
    simulated: false,
  },
  {
    chain: "SOLANA",
    displayName: "Solana",
    escrowKind: "PER_INVOICE",
    provider: "CIRCLE",
    simulated: false,
  },
  {
    chain: "STELLAR",
    displayName: "Stellar",
    escrowKind: "MUXED",
    provider: "STELLAR",
    simulated: false,
  },
];

function caption(escrowKind: string): string {
  return escrowKind.toUpperCase().includes("INVOICE")
    ? "USDC · escrow per invoice"
    : "USDC · one escrow account, memo per invoice";
}

function provider(name: string): string {
  const key = name.toUpperCase();
  if (key.includes("CIRCLE")) return "Wallets by Circle";
  if (key.includes("STELLAR")) return "Self-custody keys on Stellar";
  if (key.includes("SIM")) return "Simulated chain";
  return name;
}

/** The chains this deployment pays on, from GET /api/chains (FE-12). */
export function ChainsBand() {
  const { data } = useChains();
  const chains = data?.length ? data : FALLBACK;
  return (
    <ul className="grid gap-4 md:grid-cols-3">
      {chains.map((c) => (
        <li key={c.chain} className="flex items-start gap-4 rounded-2xl border bg-card p-5">
          <ChainLogo chain={c.chain} size={40} />
          <div className="min-w-0">
            <p className="flex flex-wrap items-center gap-2 font-display text-lg font-semibold">
              {c.displayName}
              {c.simulated ? (
                <span className="rounded-full bg-status-warning/14 px-2 py-0.5 text-[11px] font-semibold text-status-warning">
                  Simulated in this demo
                </span>
              ) : null}
            </p>
            <p className="text-sm text-muted-foreground">{caption(c.escrowKind)}</p>
            <p className="mt-1 text-xs text-muted-foreground">{provider(c.provider)}</p>
          </div>
        </li>
      ))}
    </ul>
  );
}
