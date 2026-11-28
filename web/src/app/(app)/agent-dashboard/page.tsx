import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Overview" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader title="Overview" description="How your agents are doing." />
      <ComingSoon title="Overview" />
    </div>
  );
}
