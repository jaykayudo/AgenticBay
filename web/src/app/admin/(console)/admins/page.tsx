import type { Metadata } from "next";

import { AdminsPage } from "@/components/admin/platform/admins";

export const metadata: Metadata = { title: "Admin accounts" };

export default function Page() {
  return <AdminsPage />;
}
