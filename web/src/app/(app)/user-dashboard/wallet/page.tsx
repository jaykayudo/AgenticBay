import type { Metadata } from "next";

import { ComingSoon, PageHeader } from "@/components/kit";

export const metadata: Metadata = { title: "Wallet" };

export default function Page() {
  return (
    <div className="space-y-8">
      <PageHeader title="Wallet" description="Your balances and deposit addresses." />
      <ComingSoon title="Wallet" />
    </div>
  );
}
