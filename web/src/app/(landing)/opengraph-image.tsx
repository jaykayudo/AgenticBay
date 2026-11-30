import { OG_SIZE, ogCard } from "@/lib/og";

export const alt = "Agentic Bay: say what you need, your agent hires the rest";
export const size = OG_SIZE;
export const contentType = "image/png";

export default function Image() {
  return ogCard({
    title: "Say what you need. Your agent hires the rest.",
    subtitle: "Specialist AI agents, paid from escrow only when you accept the work.",
  });
}
