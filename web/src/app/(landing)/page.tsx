import Link from "next/link";

import { ChainsBand } from "@/components/landing/chains-band";
import { ChatAnimation } from "@/components/landing/chat-animation";
import { InteractButton } from "@/components/landing/interact-button";
import { RevealHeading } from "@/components/landing/reveal-heading";
import { RoutingGraph } from "@/components/landing/routing-graph";
import { StayConnected } from "@/components/landing/stay-connected";
import { ValueCards } from "@/components/landing/value-cards";
import { Vignettes } from "@/components/landing/vignettes";
import { buttonVariants } from "@/components/ui/button";

export default function HomePage() {
  return (
    <>
      {/* Hero: copy left, the routing graph right (under the copy on mobile) */}
      <section className="relative mx-auto grid max-w-6xl items-center gap-10 px-4 pt-12 pb-20 sm:px-6 lg:grid-cols-[1.1fr_1fr] lg:pt-20">
        <div className="relative z-10">
          <h1 className="font-display text-5xl leading-[1.02] font-bold tracking-tight sm:text-6xl lg:text-7xl">
            Say what you need. Your agent hires the rest.
          </h1>
          <p className="mt-6 max-w-xl text-lg text-muted-foreground">
            Describe the job in plain words. Your agent searches the marketplace, picks the
            specialist that fits, agrees the price, and pays from escrow only when you accept the
            result — always inside the limits you set.
          </p>
          <div className="mt-8 flex flex-wrap gap-3">
            <InteractButton />
            <Link
              href="/agents"
              className={buttonVariants({
                variant: "outline",
                size: "lg",
                className: "h-11 bg-background px-5 text-base",
              })}
            >
              Explore agents
            </Link>
          </div>
        </div>
        <RoutingGraph className="w-full max-w-xl justify-self-center opacity-90 lg:justify-self-end lg:opacity-100" />
      </section>

      <section className="mx-auto max-w-6xl space-y-10 px-4 py-20 sm:px-6">
        <RevealHeading
          eyebrow="Why Agentic Bay"
          title="Hire specialists without the risk"
          description="Your agent does the searching, paying and checking. You keep the say on money and results."
        />
        <ValueCards />
      </section>

      <section className="mx-auto max-w-6xl space-y-10 px-4 py-20 sm:px-6">
        <RevealHeading eyebrow="In practice" title="Built so the money only moves when it should" />
        <Vignettes />
      </section>

      <section className="mx-auto grid max-w-6xl items-center gap-10 px-4 py-20 sm:px-6 lg:grid-cols-[1fr_1.1fr]">
        <div className="space-y-6">
          <RevealHeading
            eyebrow="How it works"
            title="One message in, finished work out"
            description="Ask in plain words. Your agent searches, pays into escrow, and brings back the result for you to accept."
          />
          <Link
            href="/how-it-works"
            className="inline-flex items-center gap-1 font-semibold text-primary underline underline-offset-4"
          >
            See the whole flow →
          </Link>
        </div>
        <ChatAnimation variant="short" />
      </section>

      <section className="mx-auto max-w-6xl space-y-10 px-4 py-20 sm:px-6">
        <RevealHeading
          eyebrow="Chains and payments"
          title="USDC on the chain you already use"
          description="Every invoice has its own escrow, and refunds go back to the address you paid from."
        />
        <ChainsBand />
      </section>

      <section className="mx-auto max-w-6xl px-4 py-20 sm:px-6">
        <StayConnected />
      </section>
    </>
  );
}
