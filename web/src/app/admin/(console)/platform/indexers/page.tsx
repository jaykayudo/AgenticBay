import type { Metadata } from "next";

import { IndexersPage } from "@/components/admin/platform/platform";

export const metadata: Metadata = { title: "Indexers" };

export default function Page() {
  return <IndexersPage />;
}
