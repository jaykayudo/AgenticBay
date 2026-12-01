import type { Metadata } from "next";

import { ApprovalsQueue } from "@/components/admin/money/queues";

export const metadata: Metadata = { title: "Approvals" };

export default function Page() {
  return <ApprovalsQueue />;
}
