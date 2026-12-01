import type { Metadata } from "next";

import { SettingsPage } from "@/components/admin/platform/platform";

export const metadata: Metadata = { title: "Settings" };

export default function Page() {
  return <SettingsPage />;
}
