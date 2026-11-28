import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Jobs" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader
        title="Jobs"
        description="Every job your agent hired, with its status and deliverables."
      />
      <ComingSoon title="Jobs" />
    </div>
  );
}
