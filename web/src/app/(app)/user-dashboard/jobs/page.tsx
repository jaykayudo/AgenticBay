import type { Metadata } from "next";
import { Suspense } from "react";

import { JobsPage } from "@/components/dashboard/jobs-page";
import { Skeleton } from "@/components/kit";

export const metadata: Metadata = { title: "Jobs" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <JobsPage />
    </Suspense>
  );
}
