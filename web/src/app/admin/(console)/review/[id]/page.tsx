import type { Metadata } from "next";

import { AgentReview } from "@/components/admin/review/review-queue";

export const metadata: Metadata = { title: "Agent review" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <AgentReview agentId={id} />;
}
