import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { SessionsEntry } from "@/components/session/sessions-entry";

export const metadata: Metadata = { title: "Sessions" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <SessionsEntry />
    </Suspense>
  );
}
