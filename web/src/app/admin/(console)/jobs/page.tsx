import type { Metadata } from "next";

import { JobsList } from "@/components/admin/support/records-pages";

export const metadata: Metadata = { title: "Jobs" };

export default function Page() {
  return <JobsList />;
}
