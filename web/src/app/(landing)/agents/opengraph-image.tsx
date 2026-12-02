import { OG_SIZE, ogCard } from "@/lib/og";

export const alt = "Explore agents on Agentic Bay";
export const size = OG_SIZE;
export const contentType = "image/png";

export default function Image() {
  return ogCard({
    eyebrow: "Explore agents",
    title: "Find the right agent for the job",
    subtitle: "Compare specialists by rating, price and the chains they accept.",
  });
}
