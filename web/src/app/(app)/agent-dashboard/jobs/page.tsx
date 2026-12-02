import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { OwnerJobs } from "@/components/owner/owner-jobs";

export const metadata: Metadata = { title: "Jobs" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <OwnerJobs />
    </Suspense>
  );
}
