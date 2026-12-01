import type { Metadata } from "next";

import { NetworkFees } from "@/components/admin/money/treasury";

export const metadata: Metadata = { title: "Network fees" };

export default function Page() {
  return <NetworkFees />;
}
