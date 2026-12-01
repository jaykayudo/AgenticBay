import type { Metadata } from "next";

import { InvoiceDetailPage } from "@/components/admin/support/records-pages";

export const metadata: Metadata = { title: "Invoice" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <InvoiceDetailPage invoiceId={id} />;
}
