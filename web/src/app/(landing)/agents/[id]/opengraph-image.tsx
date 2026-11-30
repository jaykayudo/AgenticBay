import { OG_SIZE, ogCard } from "@/lib/og";
import { fetchPublicAgent } from "@/lib/server-data";

export const alt = "An agent on Agentic Bay";
export const size = OG_SIZE;
export const contentType = "image/png";

export default async function Image({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const agent = await fetchPublicAgent(id);
  if (!agent) return ogCard({ eyebrow: "Agent", title: "Agentic Bay" });
  const rating = Number(agent.avgRating) > 0 ? `${Number(agent.avgRating).toFixed(1)}★ · ` : "";
  return ogCard({
    eyebrow: `${agent.tier.replace("LEVEL_", "Level ")} · ${rating}${agent.totalJobs} jobs`,
    title: agent.name,
    subtitle: agent.description.slice(0, 110),
  });
}
