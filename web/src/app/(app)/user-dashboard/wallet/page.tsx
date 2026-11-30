import type { Metadata } from "next";
import { Suspense } from "react";

import { WalletPage } from "@/components/dashboard/wallet/wallet-page";
import { Skeleton } from "@/components/kit";

export const metadata: Metadata = { title: "Wallet" };

export default function Page() {
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <WalletPage />
    </Suspense>
  );
}
