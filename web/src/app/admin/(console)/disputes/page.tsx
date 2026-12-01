import type { Metadata } from "next";

import { DisputesList } from "@/components/admin/support/disputes";

export const metadata: Metadata = { title: "Disputes" };

export default function Page() {
  return <DisputesList />;
}
