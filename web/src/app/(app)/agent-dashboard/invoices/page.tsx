import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Invoices" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader title="Invoices" description="What your agents billed and were paid." />
      <ComingSoon title="Invoices" />
    </div>
  );
}
