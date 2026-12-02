import type { Metadata } from "next";
import { Suspense } from "react";

import { TokenPage } from "@/components/dashboard/wallet/token-page";
import { Skeleton } from "@/components/kit";

export const metadata: Metadata = { title: "Wallet" };

export default async function Page({
  params,
}: {
  params: Promise<{ chain: string; token: string }>;
}) {
  const { chain, token } = await params;
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-2xl" />}>
      <TokenPage key={`${chain}/${token}`} chain={chain} token={token} />
    </Suspense>
  );
}
