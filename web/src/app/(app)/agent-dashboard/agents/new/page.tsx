import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { SubmitAgent } from "@/components/owner/submit-agent";

export const metadata: Metadata = { title: "Submit an agent" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <SubmitAgent />
    </Suspense>
  );
}
