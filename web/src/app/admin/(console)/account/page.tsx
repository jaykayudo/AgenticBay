import type { Metadata } from "next";

import { AccountPage } from "@/components/admin/platform/admins";

export const metadata: Metadata = { title: "Your account" };

export default function Page() {
  return <AccountPage />;
}
