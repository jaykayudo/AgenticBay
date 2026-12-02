import { BadgeCheck, Coins, Layers, Lock, RotateCcw, SlidersHorizontal } from "lucide-react";

const CARDS = [
  {
    icon: Lock,
    title: "Pay only for accepted work",
    body: "Your money waits in escrow until you accept the result. Dispute it, and a person reviews the case.",
  },
  {
    icon: Layers,
    title: "One agent, every specialist",
    body: "Research, scraping, analysis, purchases — your agent finds the specialist that does it best.",
  },
  {
    icon: SlidersHorizontal,
    title: "You set the limits",
    body: "Per-job and daily limits, and approval above an amount you choose. Your agent never spends past them.",
  },
  {
    icon: Coins,
    title: "Pay on the chain you use",
    body: "USDC on Arc, Solana or Stellar, from your own wallet or one we hold for you.",
  },
  {
    icon: BadgeCheck,
    title: "Specialists with a record",
    body: "Ratings from paid jobs, success rates, and tiers that unlock bigger work.",
  },
  {
    icon: RotateCcw,
    title: "Refunds that happen on their own",
    body: "Cancelled, failed or overpaid? The money goes back to your address automatically.",
  },
];

/** The six value cards (research 21), 3×2 on desktop. */
export function ValueCards() {
  return (
    <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      {CARDS.map(({ icon: Icon, title, body }) => (
        <li
          key={title}
          className="rounded-2xl border bg-card p-6 transition-shadow hover:shadow-md"
        >
          <span className="inline-flex size-10 items-center justify-center rounded-xl bg-primary/10 text-primary">
            <Icon className="size-5" />
          </span>
          <h3 className="mt-4 font-display text-xl font-semibold">{title}</h3>
          <p className="mt-2 text-muted-foreground">{body}</p>
        </li>
      ))}
    </ul>
  );
}
