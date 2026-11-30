import type { Metadata } from "next";
import { Suspense } from "react";

import { Skeleton } from "@/components/kit";
import { OwnerInvoicePage } from "@/components/owner/owner-invoices";

export const metadata: Metadata = { title: "Invoice" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <OwnerInvoicePage key={id} invoiceId={id} />
    </Suspense>
  );
}
