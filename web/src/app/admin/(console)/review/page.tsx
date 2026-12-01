import type { Metadata } from "next";

import { ReviewQueue } from "@/components/admin/review/review-queue";

export const metadata: Metadata = { title: "Agents to review" };

export default function Page() {
  return <ReviewQueue />;
}
