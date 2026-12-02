import type { Metadata } from "next";

import { Wallets } from "@/components/admin/money/treasury";

export const metadata: Metadata = { title: "Wallets" };

export default function Page() {
  return <Wallets />;
}
