import type { Metadata } from "next";

import { InvoicesList } from "@/components/admin/support/records-pages";

export const metadata: Metadata = { title: "Invoices" };

export default function Page() {
  return <InvoicesList />;
}
