import type { Metadata } from "next";

import { TierReviews } from "@/components/admin/review/tier-reviews";

export const metadata: Metadata = { title: "Tier reviews" };

export default function Page() {
  return <TierReviews />;
}
