import type { Metadata } from "next";

import { RefundsQueue } from "@/components/admin/money/queues";

export const metadata: Metadata = { title: "Refunds" };

export default function Page() {
  return <RefundsQueue />;
}
