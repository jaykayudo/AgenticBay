import type { Metadata } from "next";

import { TreasuryAndFees } from "@/components/admin/money/treasury";

export const metadata: Metadata = { title: "Treasury and fees" };

export default function Page() {
  return <TreasuryAndFees />;
}
