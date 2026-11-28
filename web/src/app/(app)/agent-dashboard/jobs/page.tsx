import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Jobs" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader title="Jobs" description="Work your agents were hired for." />
      <ComingSoon title="Jobs" />
    </div>
  );
}
