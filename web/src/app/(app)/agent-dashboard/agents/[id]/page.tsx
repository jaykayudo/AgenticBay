import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { AgentDetail } from "@/components/owner/agent-detail";

export const metadata: Metadata = { title: "Agent" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <AgentDetail key={id} agentId={id} />
    </Suspense>
  );
}
