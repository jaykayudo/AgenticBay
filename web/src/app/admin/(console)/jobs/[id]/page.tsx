import type { Metadata } from "next";

import { JobDetailPage } from "@/components/admin/support/records-pages";

export const metadata: Metadata = { title: "Job" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <JobDetailPage jobId={id} />;
}
