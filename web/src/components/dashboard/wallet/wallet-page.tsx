"use client";

import { Accordion } from "@base-ui/react/accordion";
import {
  ArrowDownToLine,
  ArrowUpFromLine,
  ChevronDown,
  ChevronRight,
  RefreshCw,
} from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { Spinner } from "@/components/chat";
import {
  Address,
  ChainLogo,
  ErrorState,
  Money,
  PageHeader,
  QrCode,
  Skeleton,
  StatusBadge,
  chainName,
  toast,
} from "@/components/kit";
import { CmcAttribution, UsdHint } from "@/components/market/attribution";
import { Button } from "@/components/ui/button";
import { ApiError, errorMessage } from "@/lib/api/errors";
import { useChains, useMeta, useWalletActions, useWallets } from "@/lib/api/queries";
import { addDecimals } from "@/lib/decimal";

import {
  type ChainId,
  type ChainInfo,
  type PlatformWallet,
  USDC,
  explorerAddress,
  networkTag,
  tokenPage,
} from "./common";
import { ConnectedWallets } from "./connected-wallets";
import { DepositModal } from "./deposit-modal";
import { WithdrawModal } from "./withdraw-modal";

const POLL_MS = 10_000;
/** After "I've sent it" or a deposit, keep asking for this long. */
const WATCH_MS = 3 * 60_000;

/** The wallet page (research 25): total, a row per chain, deposit, withdraw, own wallets. */
export function WalletPage() {
  const params = useSearchParams();
  const openChain = params.get("chain")?.toUpperCase();
  const wallets = useWallets();
  const chains = useChains();
  const meta = useMeta();
  const actions = useWalletActions();
  const demo = meta.data?.networkMode === "LOCAL" || meta.data?.networkMode === "DEMO";
  const [depositing, setDepositing] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [watchUntil, setWatchUntil] = useState(0);

  const platform = wallets.data?.platform ?? [];
  const connected = wallets.data?.connected ?? [];
  const byChain = (chain: string) => platform.find((w) => w.chain === chain);
  const watching = platform.some((w) => w.activationStatus === "ACTIVATING") || watchUntil > 0;

  // Follow an activation without a reload: refresh the wallets that are on their way.
  const latest = useRef(platform);
  useEffect(() => {
    latest.current = platform;
  });
  useEffect(() => {
    if (!watching) return;
    const timer = setInterval(async () => {
      const expired = watchUntil > 0 && Date.now() > watchUntil;
      if (expired) setWatchUntil(0);
      // Activating wallets always; every wallet for a while after "I've sent it" or a deposit
      const pending = latest.current.filter(
        (w) => w.activationStatus === "ACTIVATING" || (watchUntil > 0 && !expired)
      );
      for (const w of pending) await actions.refresh(w.id).catch(() => undefined);
    }, POLL_MS);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- actions is stable in use
  }, [watching, watchUntil]);

  const refreshAll = async () => {
    setRefreshing(true);
    try {
      for (const w of platform) {
        await actions.refresh(w.id).catch((err) => {
          if (!(err instanceof ApiError && err.status === 429)) throw err;
        });
      }
      await actions.refreshAll();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setRefreshing(false);
    }
  };

  if (wallets.isError) {
    return <ErrorState message={errorMessage(wallets.error)} onRetry={() => wallets.refetch()} />;
  }

  const total = addDecimals(...platform.map((w) => w.balances[USDC] ?? "0"));

  return (
    <div className="space-y-8">
      <div className="space-y-4">
        <PageHeader
          title="Wallet"
          description="Your balances on each chain, and where to deposit."
        />
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-sm text-muted-foreground">Total {USDC}</p>
            <p className="font-display text-3xl font-semibold" data-testid="wallet-total">
              {wallets.isPending ? (
                <Skeleton className="h-9 w-32" />
              ) : (
                <Money amount={total} token={USDC} />
              )}
            </p>
            <button
              type="button"
              onClick={refreshAll}
              disabled={refreshing || platform.length === 0}
              className="mt-1 inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground disabled:opacity-50"
            >
              <RefreshCw className={refreshing ? "size-3 animate-spin" : "size-3"} /> Refresh
            </button>
          </div>
          <div className="flex gap-2">
            <Button onClick={() => setDepositing(true)} disabled={platform.length === 0}>
              <ArrowDownToLine /> Deposit
            </Button>
            <Button
              variant="outline"
              onClick={() => setWithdrawing(true)}
              disabled={!platform.some((w) => w.activationStatus === "ACTIVE")}
            >
              <ArrowUpFromLine /> Withdraw
            </Button>
          </div>
        </div>
      </div>

      {chains.isPending || wallets.isPending ? (
        <Skeleton className="h-48 rounded-lg" />
      ) : (
        <Accordion.Root
          multiple
          defaultValue={openChain ? [openChain] : []}
          className="divide-y rounded-lg border"
          aria-label="Chains"
        >
          {(chains.data ?? []).map((info) => (
            <ChainRow
              key={info.chain}
              info={info}
              wallet={byChain(info.chain)}
              onSent={() => setWatchUntil(Date.now() + WATCH_MS)}
            />
          ))}
        </Accordion.Root>
      )}

      <ConnectedWallets connected={connected} chains={chains.data ?? []} />

      <DepositModal
        open={depositing}
        onOpenChange={setDepositing}
        wallets={platform}
        demo={demo}
        onDeposited={() => {
          setWatchUntil(Date.now() + WATCH_MS);
          void refreshAll();
        }}
      />
      <WithdrawModal
        open={withdrawing}
        onOpenChange={setWithdrawing}
        wallets={platform}
        connected={connected}
        onDone={() => void actions.refreshAll()}
      />
    </div>
  );
}

function ChainRow({
  info,
  wallet,
  onSent,
}: {
  info: ChainInfo;
  wallet?: PlatformWallet;
  onSent: () => void;
}) {
  const actions = useWalletActions();
  const [creating, setCreating] = useState(false);
  const create = async () => {
    setCreating(true);
    try {
      await actions.create(info.chain as ChainId);
      toast.success(`${chainName(info.chain)} wallet created`);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setCreating(false);
    }
  };

  return (
    <Accordion.Item value={info.chain} data-chain={info.chain} disabled={!wallet}>
      <Accordion.Header className="flex items-center gap-2 pr-4">
        <Accordion.Trigger className="group flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-3 text-left hover:bg-muted/40 disabled:hover:bg-transparent">
          <ChainLogo chain={info.chain} size={28} />
          <span className="font-medium">{info.displayName}</span>
          <span className="rounded-full border px-2 py-0.5 text-xs text-muted-foreground">
            {networkTag(info)}
          </span>
          {wallet ? <StatusBadge kind="activation" status={wallet.activationStatus} /> : null}
          {wallet?.gas.low && wallet.gas.token !== USDC && wallet.activationStatus === "ACTIVE" ? (
            <span className="rounded-full bg-status-warning/14 px-2 py-0.5 text-xs font-semibold text-status-warning">
              Low gas
            </span>
          ) : null}
          <span className="ml-auto flex items-center gap-2">
            {wallet ? (
              <>
                <Money
                  amount={wallet.balances[USDC] ?? "0"}
                  token={USDC}
                  className="font-semibold"
                />
                <ChevronDown className="size-4 transition-transform group-data-[panel-open]:rotate-180" />
              </>
            ) : null}
          </span>
        </Accordion.Trigger>
        {wallet ? (
          <span className="hidden md:inline">
            <Address value={wallet.address} href={explorerAddress(info, wallet.address)} />
          </span>
        ) : (
          <Button size="sm" disabled={creating} onClick={create}>
            Create wallet
          </Button>
        )}
      </Accordion.Header>
      {wallet ? (
        <Accordion.Panel className="overflow-hidden">
          <div className="space-y-4 border-t bg-muted/20 px-4 py-4 text-sm">
            <p className="md:hidden">
              <Address value={wallet.address} href={explorerAddress(info, wallet.address)} />
            </p>
            <Activation wallet={wallet} info={info} onSent={onSent} />
            <ul className="divide-y rounded-lg border bg-card">
              <li>
                <Link
                  href={tokenPage(wallet.chain)}
                  className="flex items-center gap-3 px-3 py-2.5 hover:bg-muted/40"
                >
                  <span className="flex-1 font-medium">{USDC}</span>
                  <span className="text-right">
                    <Money amount={wallet.balances[USDC] ?? "0"} token={USDC} />
                    <span className="block text-xs text-muted-foreground">
                      {wallet.spendable} spendable
                    </span>
                  </span>
                  <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
                  <span className="sr-only">
                    Open {USDC} on {chainName(wallet.chain)}
                  </span>
                </Link>
              </li>
              {wallet.gas.token !== USDC ? (
                <li className="flex items-center gap-3 px-3 py-2.5">
                  <span className="flex-1">
                    <span className="font-medium">{wallet.gas.token}</span>{" "}
                    <span className="text-muted-foreground">for network fees</span>
                  </span>
                  {wallet.gas.low ? (
                    <span className="rounded-full bg-status-warning/14 px-2 py-0.5 text-xs font-semibold text-status-warning">
                      Low · needs {wallet.gas.minimum}
                    </span>
                  ) : null}
                  <span className="text-right">
                    <Money amount={wallet.gas.balance} token={wallet.gas.token} />
                    <UsdHint usd={wallet.usdHints?.[wallet.gas.token]} />
                  </span>
                </li>
              ) : (
                <li className="px-3 py-2.5 text-muted-foreground">
                  Network fees on {chainName(wallet.chain)} are paid in {USDC}.
                </li>
              )}
            </ul>
            {wallet.attribution ? <CmcAttribution /> : null}
          </div>
        </Accordion.Panel>
      ) : null}
    </Accordion.Item>
  );
}

/** What the wallet still needs before it can pay (research 25). */
function Activation({
  wallet,
  info,
  onSent,
}: {
  wallet: PlatformWallet;
  info: ChainInfo;
  onSent: () => void;
}) {
  const actions = useWalletActions();
  const status = wallet.activationStatus;
  if (status === "ACTIVE") return null;
  if (status === "FROZEN") {
    return (
      <p role="alert" className="rounded-lg bg-status-danger/10 p-3 text-status-danger">
        This wallet is frozen. Contact support to use it again.
      </p>
    );
  }
  if (status === "ACTIVATING") {
    return (
      <p role="status" className="flex items-center gap-2 rounded-lg bg-status-info/10 p-3">
        <Spinner /> Activating: opening the {USDC} account. This takes a few seconds.
      </p>
    );
  }
  const native = wallet.gas.token;
  const instructions =
    wallet.chain === "STELLAR"
      ? `Send at least 2 ${native} to this address. It creates the account and pays for its ${USDC} trustline; we open it for you.`
      : wallet.chain === "SOLANA"
        ? `Send a little ${native} for fees and your first ${USDC}: the ${USDC} account opens with it.`
        : `Send ${USDC} to this address to start.`;
  return (
    <div className="flex flex-col gap-4 rounded-lg border border-status-warning/40 bg-status-warning/5 p-3 sm:flex-row">
      <QrCode
        value={wallet.address}
        size={120}
        label={`${chainName(wallet.chain)} wallet address`}
      />
      <div className="space-y-2">
        <p className="font-medium">Not activated yet</p>
        <p className="text-muted-foreground">{instructions}</p>
        <Address value={wallet.address} href={explorerAddress(info, wallet.address)} />
        <div>
          <Button
            size="sm"
            variant="outline"
            onClick={async () => {
              onSent();
              try {
                await actions.refresh(wallet.id);
              } catch (err) {
                if (!(err instanceof ApiError && err.status === 429))
                  toast.error(errorMessage(err));
              }
            }}
          >
            I&apos;ve sent it
          </Button>
        </div>
      </div>
    </div>
  );
}
