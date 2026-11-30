"use client";

import { Accordion } from "@base-ui/react/accordion";
import {
  ArrowDownLeft,
  ArrowDownToLine,
  ArrowUpFromLine,
  ArrowUpRight,
  ChevronDown,
  ExternalLink,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import {
  Address,
  ChainLogo,
  CopyButton,
  EmptyState,
  ErrorState,
  Money,
  Pagination,
  Skeleton,
  StatusBadge,
  chainName,
} from "@/components/kit";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import {
  type WalletHistoryQuery,
  useChains,
  useMeta,
  useWalletActions,
  useWalletHistory,
  useWallets,
} from "@/lib/api/queries";
import type { components } from "@/lib/api/schema";
import { cn } from "@/lib/utils";

import { formatDateTime, pageFrom } from "../format";

import { explorerAddress, networkTag } from "./common";
import { DepositModal } from "./deposit-modal";
import { WithdrawModal } from "./withdraw-modal";

type Entry = components["schemas"]["WalletTransaction"];
const PAGE_SIZE = 20;
const FILTERS = [
  { value: "", label: "All" },
  { value: "deposit", label: "Deposits" },
  { value: "withdrawal", label: "Withdrawals" },
  { value: "payment", label: "Payments" },
  { value: "refund", label: "Refunds" },
] as const;
const TYPE_LABEL: Record<string, string> = {
  deposit: "Deposit",
  withdrawal: "Withdrawal",
  payment: "Invoice payment",
  refund: "Refund",
  activation: "Activation",
};

/** One token on one chain (research 25): balance, deposit and withdraw, its history (FE-13). */
export function TokenPage({ chain, token }: { chain: string; token: string }) {
  const CHAIN = chain.toUpperCase();
  const TOKEN = token.toUpperCase();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const wallets = useWallets();
  const chains = useChains();
  const meta = useMeta();
  const actions = useWalletActions();
  const demo = meta.data?.networkMode === "LOCAL" || meta.data?.networkMode === "DEMO";
  const [depositing, setDepositing] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);

  const wallet = wallets.data?.platform.find((w) => w.chain === CHAIN);
  const info = chains.data?.find((c) => c.chain === CHAIN);
  const page = pageFrom(params);
  const type = params.get("type") ?? "";
  const history = useWalletHistory(wallet?.id, {
    page,
    pageSize: PAGE_SIZE,
    token: TOKEN,
    type: (type || undefined) as WalletHistoryQuery["type"],
  });

  const go = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v) next.set(k, v);
      else next.delete(k);
    }
    router.replace(`${pathname}?${next}`, { scroll: false });
  };

  if (wallets.isError)
    return <ErrorState message={errorMessage(wallets.error)} onRetry={() => wallets.refetch()} />;
  if (wallets.isPending) return <Skeleton className="h-64 rounded-xl" />;
  if (!wallet) {
    return (
      <EmptyState
        title={`No ${chainName(CHAIN)} wallet yet`}
        description="Create one on the wallet page, then deposit to it."
        action={
          <Link href="/user-dashboard/wallet" className="text-primary underline">
            Back to your wallet
          </Link>
        }
      />
    );
  }

  return (
    <div className="space-y-8">
      <header className="space-y-4">
        <p className="text-sm text-muted-foreground">
          <Link href="/user-dashboard/wallet" className="hover:underline">
            Wallet
          </Link>{" "}
          / {TOKEN} on {chainName(CHAIN)}
        </p>
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div className="space-y-1">
            <h1 className="flex items-center gap-2 font-display text-3xl font-semibold">
              <ChainLogo chain={CHAIN} size={28} /> {TOKEN}{" "}
              <span className="text-muted-foreground">on {chainName(CHAIN)}</span>
            </h1>
            <p className="font-display text-2xl font-semibold">
              <Money amount={wallet.balances[TOKEN] ?? "0"} token={TOKEN} />
            </p>
            <p className="text-sm text-muted-foreground">
              {wallet.spendable} {TOKEN} spendable · {networkTag(info)}
            </p>
            <Address value={wallet.address} href={explorerAddress(info, wallet.address)} />
          </div>
          <div className="flex gap-2">
            <Button onClick={() => setDepositing(true)}>
              <ArrowDownToLine /> Deposit
            </Button>
            <Button
              variant="outline"
              onClick={() => setWithdrawing(true)}
              disabled={wallet.activationStatus !== "ACTIVE"}
            >
              <ArrowUpFromLine /> Withdraw
            </Button>
          </div>
        </div>
      </header>

      <section aria-labelledby="history" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="history" className="font-display text-lg font-semibold">
            Transactions
          </h2>
          <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Show">
            {FILTERS.map((f) => (
              <button
                key={f.value}
                type="button"
                role="radio"
                aria-checked={type === f.value}
                onClick={() => go({ type: f.value || null, page: null })}
                className="rounded-full border px-3 py-1 text-sm aria-checked:border-primary aria-checked:bg-primary/10 aria-checked:text-primary"
              >
                {f.label}
              </button>
            ))}
          </div>
        </div>
        {history.isPending ? (
          <Skeleton className="h-40 rounded-lg" />
        ) : history.isError ? (
          <ErrorState message={errorMessage(history.error)} onRetry={() => history.refetch()} />
        ) : history.data.items.length === 0 ? (
          <EmptyState
            title="Nothing here yet"
            description="Deposits, withdrawals, payments and refunds show up here."
          />
        ) : (
          <>
            <Accordion.Root className="divide-y rounded-lg border" aria-label="Transactions">
              {history.data.items.map((entry) => (
                <HistoryRow key={entry.id} entry={entry} />
              ))}
            </Accordion.Root>
            <Pagination
              page={page}
              pageSize={PAGE_SIZE}
              total={history.data.meta.total}
              onPageChange={(next) => go({ page: String(next) })}
            />
          </>
        )}
      </section>

      <DepositModal
        open={depositing}
        onOpenChange={setDepositing}
        wallets={[wallet]}
        wallet={wallet}
        demo={demo}
        onDeposited={() => {
          void actions.refresh(wallet.id).catch(() => undefined);
          void history.refetch();
        }}
      />
      <WithdrawModal
        open={withdrawing}
        onOpenChange={setWithdrawing}
        wallets={[wallet]}
        wallet={wallet}
        connected={wallets.data.connected}
        onDone={() => void history.refetch()}
      />
    </div>
  );
}

function HistoryRow({ entry }: { entry: Entry }) {
  const incoming = entry.direction === "in";
  const Icon = incoming ? ArrowDownLeft : ArrowUpRight;
  return (
    <Accordion.Item value={entry.id} data-type={entry.type}>
      <Accordion.Header>
        <Accordion.Trigger className="group grid w-full grid-cols-[auto_1fr_auto] items-center gap-x-3 gap-y-1 px-4 py-3 text-left hover:bg-muted/40 md:grid-cols-[auto_1fr_10rem_8rem_9rem_1rem]">
          <span
            aria-hidden
            className={cn(
              "flex size-8 items-center justify-center rounded-full",
              incoming
                ? "bg-status-success/12 text-status-success"
                : "bg-muted text-muted-foreground"
            )}
          >
            <Icon className="size-4" />
          </span>
          <span className="min-w-0">
            <span className="block font-medium">{TYPE_LABEL[entry.type] ?? entry.type}</span>
            <span className="block truncate text-xs text-muted-foreground">
              {entry.counterparty
                ? `${incoming ? "From" : "To"} ${entry.counterparty}`
                : formatDateTime(entry.at)}
            </span>
          </span>
          <span className={cn("tabular text-right font-medium", incoming && "text-status-success")}>
            {incoming ? "+" : "−"}
            <Money amount={entry.amount} token={entry.token} />
          </span>
          <span className="hidden md:block">
            <StatusBadge kind="transfer" status={entry.status} />
          </span>
          <span className="hidden text-sm text-muted-foreground md:block">
            {formatDateTime(entry.at)}
          </span>
          <ChevronDown className="hidden size-4 transition-transform group-data-[panel-open]:rotate-180 md:block" />
        </Accordion.Trigger>
      </Accordion.Header>
      <Accordion.Panel className="overflow-hidden">
        <dl className="grid gap-2 border-t bg-muted/20 px-4 py-3 text-sm sm:grid-cols-2">
          <div className="md:hidden">
            <dt className="text-xs text-muted-foreground">Status</dt>
            <dd>
              <StatusBadge kind="transfer" status={entry.status} />
            </dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Transaction</dt>
            <dd>
              {entry.txHash ? (
                <span className="inline-flex items-center gap-1 font-mono text-xs">
                  {entry.txHash.slice(0, 14)}…
                  <CopyButton value={entry.txHash} label="Copy transaction hash" />
                  {entry.explorerUrl ? (
                    <a
                      href={entry.explorerUrl}
                      target="_blank"
                      rel="noreferrer"
                      aria-label="Open in explorer"
                    >
                      <ExternalLink className="size-3.5" />
                    </a>
                  ) : null}
                </span>
              ) : (
                <span className="text-muted-foreground">Not sent yet</span>
              )}
            </dd>
          </div>
          {entry.toRef ? (
            <div>
              <dt className="text-xs text-muted-foreground">Memo</dt>
              <dd className="font-mono">{entry.toRef}</dd>
            </div>
          ) : null}
          {entry.counterparty ? (
            <div>
              <dt className="text-xs text-muted-foreground">{incoming ? "From" : "To"}</dt>
              <dd>
                <Address value={entry.counterparty} />
              </dd>
            </div>
          ) : null}
          {entry.jobId || entry.invoiceId ? (
            <div>
              <dt className="text-xs text-muted-foreground">For</dt>
              <dd className="flex gap-3">
                {entry.jobId ? (
                  <Link
                    href={`/user-dashboard/jobs/${entry.jobId}`}
                    className="text-primary hover:underline"
                  >
                    The job
                  </Link>
                ) : null}
                {entry.invoiceId ? (
                  <Link
                    href={`/user-dashboard/payments?invoice=${entry.invoiceId}`}
                    className="text-primary hover:underline"
                  >
                    The invoice
                  </Link>
                ) : null}
              </dd>
            </div>
          ) : null}
        </dl>
      </Accordion.Panel>
    </Accordion.Item>
  );
}
