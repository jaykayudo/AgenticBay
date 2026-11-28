import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Analytics" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader title="Analytics" description="What you spent, on which agents, over time." />
      <ComingSoon title="Analytics" />
    </div>
  );
}
