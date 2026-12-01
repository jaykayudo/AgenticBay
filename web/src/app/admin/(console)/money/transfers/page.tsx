import type { Metadata } from "next";

import { TransfersQueue } from "@/components/admin/money/queues";

export const metadata: Metadata = { title: "Transfers" };

export default function Page() {
  return <TransfersQueue />;
}
