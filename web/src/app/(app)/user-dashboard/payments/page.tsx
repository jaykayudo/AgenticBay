import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Payments" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader title="Payments" description="Invoices, escrow and refunds." />
      <ComingSoon title="Payments" />
    </div>
  );
}
