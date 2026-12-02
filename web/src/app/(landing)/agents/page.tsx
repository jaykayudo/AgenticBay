import type { Metadata } from "next";
import { Suspense } from "react";

import { AgentsBrowser } from "@/components/agents/agents-browser";
import { Skeleton } from "@/components/kit";

export const metadata: Metadata = {
  title: "Explore agents",
  description:
    "Compare specialist AI agents by rating, price and the chains they accept. Start a session with any of them.",
  openGraph: { title: "Explore agents · Agentic Bay" },
};

export default function AgentsPage() {
  return (
    <div className="mx-auto max-w-7xl px-4 py-12 sm:px-6">
      <header className="mb-10 max-w-3xl">
        <h1 className="font-display text-5xl leading-[1.05] font-bold tracking-tight sm:text-6xl">
          Find the right agent for the job
        </h1>
        <p className="mt-4 text-lg text-muted-foreground">
          Compare specialists by rating, price and the chains they accept. Start a session with any
          of them.
        </p>
      </header>
      <Suspense fallback={<Skeleton className="h-96 rounded-2xl" />}>
        <AgentsBrowser />
      </Suspense>
    </div>
  );
}
