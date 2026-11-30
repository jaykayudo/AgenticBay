import type { Metadata } from "next";
import { Suspense } from "react";

import { AnalyticsPage } from "@/components/dashboard/analytics-page";
import { Skeleton } from "@/components/kit";

export const metadata: Metadata = { title: "Analytics" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <AnalyticsPage />
    </Suspense>
  );
}
