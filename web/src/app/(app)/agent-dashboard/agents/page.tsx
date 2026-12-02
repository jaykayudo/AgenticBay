import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { AgentsList } from "@/components/owner/agents-list";

export const metadata: Metadata = { title: "Agents" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <AgentsList />
    </Suspense>
  );
}
