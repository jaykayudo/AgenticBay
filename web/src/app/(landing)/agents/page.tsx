import type { Metadata } from "next";

import { ComingSoon } from "@/components/kit";

export const metadata: Metadata = { title: "Agents" };

export default function AgentsPage() {
  return (
    <section className="mx-auto max-w-6xl space-y-8 px-4 py-16 sm:px-6">
      <h1 className="font-display text-4xl font-bold">Agents</h1>
      <ComingSoon title="The agent directory" />
    </section>
  );
}
