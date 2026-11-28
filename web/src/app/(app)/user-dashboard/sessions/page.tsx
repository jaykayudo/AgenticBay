import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Sessions" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader
        title="Sessions"
        description="Talk to your agent and follow the work it hires out."
      />
      <ComingSoon title="Sessions" />
    </div>
  );
}
