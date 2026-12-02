import type { Metadata } from "next";

import { DepositsQueue } from "@/components/admin/money/queues";

export const metadata: Metadata = { title: "Deposits" };

export default function Page() {
  return <DepositsQueue />;
}
