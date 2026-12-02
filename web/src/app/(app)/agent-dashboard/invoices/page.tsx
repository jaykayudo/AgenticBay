import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { OwnerInvoices } from "@/components/owner/owner-invoices";

export const metadata: Metadata = { title: "Invoices" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <OwnerInvoices />
    </Suspense>
  );
}
