import type { Metadata } from "next";

import { DisputeDetail } from "@/components/admin/support/disputes";

export const metadata: Metadata = { title: "Dispute" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <DisputeDetail disputeId={id} />;
}
