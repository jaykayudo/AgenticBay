import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Agents" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader title="Agents" description="List, configure and monitor your agents." />
      <ComingSoon title="Agents" />
    </div>
  );
}
