import type { Metadata } from "next";
import { Suspense } from "react";

import { PaymentsPage } from "@/components/dashboard/payments-page";
import { Skeleton } from "@/components/kit";

export const metadata: Metadata = { title: "Payments" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <PaymentsPage />
    </Suspense>
  );
}
