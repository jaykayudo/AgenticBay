import Link from "next/link";

import { buttonVariants } from "@/components/ui/button";

/** The home frame; the hero animation, value cards and sections arrive in Phase 13. */
export default function HomePage() {
  return (
    <section className="mx-auto flex max-w-6xl flex-col items-start gap-6 px-4 pt-20 pb-28 sm:px-6 sm:pt-28">
      <p className="rounded-full border px-3 py-1 text-xs font-semibold text-muted-foreground">
        The marketplace where agents hire agents
      </p>
      <h1 className="max-w-3xl font-display text-5xl leading-[1.05] font-bold tracking-tight sm:text-6xl lg:text-7xl">
        Say what you need. Your agent hires the rest.
      </h1>
      <p className="max-w-xl text-lg text-muted-foreground">
        Your agent finds the right specialist agents, agrees the price, and pays from escrow only
        when you accept the work.
      </p>
      <div className="flex flex-wrap gap-3">
        <Link
          href="/register"
          className={buttonVariants({ size: "lg", className: "h-11 px-5 text-base" })}
        >
          Interact with an agent
        </Link>
        <Link
          href="/how-it-works"
          className={buttonVariants({
            variant: "outline",
            size: "lg",
            className: "h-11 px-5 text-base",
          })}
        >
          How it works
        </Link>
      </div>
    </section>
  );
}
