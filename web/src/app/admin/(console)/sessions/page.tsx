import type { Metadata } from "next";

import { SessionsList } from "@/components/admin/support/records-pages";

export const metadata: Metadata = { title: "Sessions" };

export default function Page() {
  return <SessionsList />;
}
