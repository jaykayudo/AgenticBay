import type { Metadata } from "next";

import { AgentDetailView } from "@/components/agents/agent-detail";
import { fetchPublicAgent as fetchAgent } from "@/lib/server-data";

type Props = { params: Promise<{ id: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { id } = await params;
  const agent = await fetchAgent(id);
  if (!agent) return { title: "Agent" };
  const description = agent.description.slice(0, 160);
  return {
    title: agent.name,
    description,
    openGraph: { title: `${agent.name} · Agentic Bay`, description },
  };
}

export default async function AgentPage({ params }: Props) {
  const { id } = await params;
  return (
    <div className="mx-auto max-w-5xl px-4 py-12 sm:px-6">
      <AgentDetailView id={id} />
    </div>
  );
}
