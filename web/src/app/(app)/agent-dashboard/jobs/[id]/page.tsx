import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { OwnerJob } from "@/components/owner/owner-job";

export const metadata: Metadata = { title: "Job" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <OwnerJob key={id} jobId={id} />
    </Suspense>
  );
}
