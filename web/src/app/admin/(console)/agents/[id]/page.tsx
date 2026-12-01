import type { Metadata } from "next";

import { AgentDetail } from "@/components/admin/review/agents";

export const metadata: Metadata = { title: "Agent" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <AgentDetail agentId={id} />;
}
