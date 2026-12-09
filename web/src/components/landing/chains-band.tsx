"use client";

import { ChainLogo } from "@/components/kit";
import { useChains } from "@/lib/api/queries";

const FALLBACK = [
  {
    chain: "ARC",
    displayName: "Arc",
    escrowKind: "POOLED_ADDRESS",
  },
  {
    chain: "SOLANA",
    displayName: "Solana",
    escrowKind: "POOLED_ADDRESS",
  },
  {
    chain: "STELLAR",
    displayName: "Stellar",
    escrowKind: "SHARED_ACCOUNT",
  },
];

function caption(escrowKind: string): string {
  const kind = escrowKind.toUpperCase();
  return kind.includes("SHARED") || kind.includes("MUXED")
    ? "USDC · one escrow account, memo per invoice"
    : "USDC · escrow per invoice";
}

/** Who holds the keys on this chain in production (the same line on a simulated deployment). */
function provider(chain: string): string {
  return chain.toUpperCase() === "STELLAR" ? "Self-custody keys on Stellar" : "Wallets by Circle";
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
            <p className="font-display text-lg font-semibold">{c.displayName}</p>
            <p className="text-sm text-muted-foreground">{caption(c.escrowKind)}</p>
            <p className="mt-1 text-xs text-muted-foreground">{provider(c.chain)}</p>
          </div>
        </li>
      ))}
    </ul>
  );
}
