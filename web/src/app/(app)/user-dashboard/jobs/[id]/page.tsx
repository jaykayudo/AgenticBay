import type { Metadata } from "next";

import { JobPage } from "@/components/dashboard/job-page";

export const metadata: Metadata = { title: "Job" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <JobPage key={id} jobId={id} />;
}
