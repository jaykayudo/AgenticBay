"use client";

import { AlertTriangle } from "lucide-react";
import Link from "next/link";

import { useAdminQuery } from "@/lib/admin/client";
import { canOpen } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";

type ChainSetup = {
  chain: string;
  token: string;
  networkFeeBase: string | null;
  missingPlatformWallets: string[];
  escrowWallets: number;
  issues: string[];
};

const ISSUES: Record<string, { text: (c: ChainSetup) => string; href: string; fix: string }> = {
  NETWORK_FEE_NOT_SET: {
    text: (c) => `no network fee for ${c.token}: invoices are refused and buyers aren't offered it`,
    href: "/admin/money/network-fees",
    fix: "Set the fee",
  },
  PLATFORM_WALLETS_MISSING: {
    text: (c) => `no ${c.missingPlatformWallets.join(" or ")} platform wallet`,
    href: "/admin/money/wallets",
    fix: "Create wallets",
  },
  ESCROW_MISSING: {
    text: () => "no escrow wallet to receive payments",
    href: "/admin/money/wallets",
    fix: "Add escrow",
  },
};

/**
 * Danger banner on every console page while a chain isn't ready to take payments:
 * a missing network fee, FEES/GAS platform wallet or escrow (GET /admin/setup-status).
 * Each line links to the page that fixes it, for roles that can open it.
 */
export function SetupBanner() {
  const role = useAdminSession((s) => s.admin?.role);
  const status = useAdminQuery<{ ready: boolean; chains: ChainSetup[] }>("/admin/setup-status");
  if (!status.data || status.data.ready || !role) return null;
  const broken = status.data.chains.filter((c) => c.issues.length > 0);
  return (
    <div
      role="alert"
      data-testid="setup-banner"
      className="mb-4 rounded-lg border border-status-danger/40 bg-status-danger/8 p-3 text-sm"
    >
      <p className="flex items-center gap-2 font-semibold text-status-danger">
        <AlertTriangle className="size-4 shrink-0" />
        The platform isn&apos;t ready to take payments on {broken.map((c) => c.chain).join(", ")}
      </p>
      <ul className="mt-2 space-y-1 pl-6">
        {broken.flatMap((c) =>
          c.issues.map((issue) => {
            const known = ISSUES[issue];
            return (
              <li key={`${c.chain}-${issue}`} className="list-disc">
                <span className="font-medium">{c.chain}</span>: {known ? known.text(c) : issue}
                {known && canOpen(role, known.href) ? (
                  <>
                    {" "}
                    <Link href={known.href} className="text-primary hover:underline">
                      {known.fix}
                    </Link>
                  </>
                ) : null}
              </li>
            );
          })
        )}
      </ul>
    </div>
  );
}
