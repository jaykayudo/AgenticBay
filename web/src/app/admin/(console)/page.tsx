import type { Metadata } from "next";

import { AdminHome } from "@/components/admin/home/admin-home";

export const metadata: Metadata = { title: "Overview" };

export default function Page() {
  return <AdminHome />;
}
