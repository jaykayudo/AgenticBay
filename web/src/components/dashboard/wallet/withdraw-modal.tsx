"use client";

import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { useEffect, useState } from "react";

import { ChainLogo, Modal, Money, chainName, truncateMiddle } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { useWalletActions } from "@/lib/api/queries";
import type { components } from "@/lib/api/schema";
import { compareDecimals, isDecimal } from "@/lib/decimal";

import { type ConnectedAddress, type PlatformWallet, USDC } from "./common";

type Check = components["schemas"]["WithdrawCheckRead"];
type Step = "asset" | "form" | "review" | "done";

const ADDRESS: Record<string, RegExp> = {
  ARC: /^0x[0-9a-fA-F]{40}$/,
  SOLANA: /^[1-9A-HJ-NP-Za-km-z]{32,44}$/,
  STELLAR: /^[GM][A-Z2-7]{55}([A-Z2-7]{13})?$/,
};
const MEMO_TEXT_MAX = 28;

/** "Looks like a {chain} address" before asking the server (which checks properly). */
export function addressShapeOk(chain: string, address: string): boolean {
  const pattern = ADDRESS[chain];
  return pattern ? pattern.test(address.trim()) : address.trim().length > 0;
}

/** A Stellar memo: digits (a memo id) or up to 28 bytes of text. */
export function memoProblem(memo: string): string | null {
  const value = memo.trim();
  if (!value) return null;
  if (/^\d+$/.test(value)) {
    return BigInt(value) > BigInt("18446744073709551615")
      ? "A memo id is at most 20 digits."
      : null;
  }
  return new TextEncoder().encode(value).length > MEMO_TEXT_MAX
    ? `A text memo is at most ${MEMO_TEXT_MAX} bytes.`
    : null;
}

/** Withdraw USDC: asset (wallet page only) → form with live checks → review → confirm. */
export function WithdrawModal({
  open,
  onOpenChange,
  wallets,
  wallet: fixed,
  connected,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  wallets: PlatformWallet[];
  wallet?: PlatformWallet;
  connected: ConnectedAddress[];
  onDone?: () => void;
}) {
  const actions = useWalletActions();
  const [step, setStep] = useState<Step>(fixed ? "form" : "asset");
  const [picked, setPicked] = useState<string | null>(null);
  const [amount, setAmount] = useState("");
  const [address, setAddress] = useState("");
  const [memo, setMemo] = useState("");
  const [check, setCheck] = useState<Check | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const wallet = fixed ?? wallets.find((w) => w.id === picked);
  const active = wallets.filter((w) => w.activationStatus === "ACTIVE");

  // Live checks: spendable and the daily limit at once, the address as it's typed.
  useEffect(() => {
    if (!open || !wallet || step !== "form") return;
    const target = address.trim();
    const timer = setTimeout(
      () => {
        actions
          .check(wallet.id, addressShapeOk(wallet.chain, target) ? target : undefined)
          .then(setCheck)
          .catch(() => setCheck(null));
      },
      target ? 400 : 0
    );
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- actions is stable in use
  }, [open, wallet?.id, address, step]);

  const reset = () => {
    setStep(fixed ? "form" : "asset");
    setPicked(null);
    setAmount("");
    setAddress("");
    setMemo("");
    setCheck(null);
    setError(null);
  };
  const close = (next: boolean) => {
    if (!next) reset();
    onOpenChange(next);
  };

  const problems: string[] = [];
  if (wallet && check) {
    if (!check.active) problems.push(`Your ${chainName(wallet.chain)} wallet isn't active yet.`);
    if (amount && isDecimal(amount)) {
      if (compareDecimals(amount, check.spendable) > 0)
        problems.push(`More than your ${check.spendable} ${USDC} spendable.`);
      if (
        check.dailyLeft !== null &&
        check.dailyLeft !== undefined &&
        compareDecimals(amount, check.dailyLeft) > 0
      )
        problems.push(
          `Over today's limit: ${check.dailyLeft} ${USDC} left of ${check.dailyLimit}.`
        );
    }
    if (check.gas.low && check.gas.token !== USDC)
      problems.push(`Not enough ${check.gas.token} for gas (needs ${check.gas.minimum}).`);
  }
  const addressNote =
    address.trim() && wallet && !addressShapeOk(wallet.chain, address)
      ? `That isn't a ${chainName(wallet.chain)} address.`
      : check?.address && !check.address.valid
        ? (check.address.detail ?? "That address isn't valid.")
        : check?.address && !check.address.ready
          ? (check.address.detail ?? `This address can't receive ${USDC} yet.`)
          : null;
  const memoNote = wallet?.chain === "STELLAR" ? memoProblem(memo) : null;
  const canReview =
    !!wallet &&
    isDecimal(amount) &&
    compareDecimals(amount, "0") > 0 &&
    addressShapeOk(wallet.chain, address) &&
    !addressNote &&
    !memoNote &&
    problems.length === 0 &&
    !!check;

  const submit = async () => {
    if (!wallet) return;
    setBusy(true);
    setError(null);
    try {
      await actions.withdraw(wallet.id, {
        toAddress: address.trim(),
        amount: amount.trim(),
        toRef: wallet.chain === "STELLAR" ? memo.trim() : undefined,
      });
      setStep("done");
      onDone?.();
    } catch (err) {
      setError(errorMessage(err));
      setStep("form");
    } finally {
      setBusy(false);
    }
  };

  const mine = wallet ? connected.filter((c) => c.chain === wallet.chain) : [];

  return (
    <Modal
      open={open}
      onOpenChange={close}
      title={wallet ? `Withdraw ${USDC} on ${chainName(wallet.chain)}` : "Withdraw"}
      footer={
        step === "form" ? (
          <>
            {!fixed ? (
              <Button variant="ghost" onClick={() => setStep("asset")}>
                Back
              </Button>
            ) : null}
            <Button disabled={!canReview} onClick={() => setStep("review")}>
              Review
            </Button>
          </>
        ) : step === "review" ? (
          <>
            <Button variant="ghost" onClick={() => setStep("form")}>
              Back
            </Button>
            <Button disabled={busy} onClick={submit}>
              {busy ? "Sending…" : "Confirm withdrawal"}
            </Button>
          </>
        ) : step === "done" ? (
          <Button onClick={() => close(false)}>Done</Button>
        ) : null
      }
    >
      {step === "asset" ? (
        active.length === 0 ? (
          <p className="text-sm text-muted-foreground">No active wallet to withdraw from.</p>
        ) : (
          <ul className="space-y-2" aria-label="Choose an asset">
            {active.map((w) => (
              <li key={w.id}>
                <button
                  type="button"
                  onClick={() => {
                    setPicked(w.id);
                    setStep("form");
                  }}
                  className="flex w-full items-center gap-3 rounded-lg border px-3 py-2.5 text-left hover:bg-muted/50"
                >
                  <ChainLogo chain={w.chain} />
                  <span className="flex-1 font-medium">
                    {USDC} <span className="text-muted-foreground">on {chainName(w.chain)}</span>
                  </span>
                  <Money amount={w.spendable} token={USDC} />
                </button>
              </li>
            ))}
          </ul>
        )
      ) : null}

      {step === "form" && wallet ? (
        <div className="space-y-4 text-sm">
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <Label htmlFor="withdraw-amount">Amount</Label>
              <span className="text-xs text-muted-foreground">
                {check ? `${check.spendable} ${USDC} spendable` : "…"}
              </span>
            </div>
            <div className="flex gap-2">
              <Input
                id="withdraw-amount"
                inputMode="decimal"
                placeholder="0.00"
                value={amount}
                onChange={(e) => setAmount(e.target.value.replace(",", "."))}
              />
              <Button
                type="button"
                variant="outline"
                disabled={!check}
                onClick={() => {
                  if (!check) return;
                  const max =
                    check.dailyLeft && compareDecimals(check.dailyLeft, check.spendable) < 0
                      ? check.dailyLeft
                      : check.spendable;
                  setAmount(max);
                }}
              >
                Max
              </Button>
            </div>
            {check?.dailyLimit ? (
              <p className="text-xs text-muted-foreground">
                Daily limit {check.dailyLimit} {USDC} · {check.dailyLeft} left today
              </p>
            ) : null}
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="withdraw-address">To address</Label>
            <Input
              id="withdraw-address"
              className="font-mono"
              placeholder={`${/^[AEIOU]/i.test(chainName(wallet.chain)) ? "An" : "A"} ${chainName(wallet.chain)} address`}
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              aria-invalid={!!addressNote}
              aria-describedby="withdraw-address-note"
            />
            {mine.length ? (
              <div className="flex flex-wrap gap-1.5">
                {mine.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => setAddress(c.address)}
                    className="rounded-full border px-2.5 py-0.5 font-mono text-xs hover:bg-muted"
                  >
                    {truncateMiddle(c.address)}
                  </button>
                ))}
              </div>
            ) : null}
            <p id="withdraw-address-note" className="text-xs text-status-warning" role="status">
              {addressNote}
            </p>
          </div>

          {wallet.chain === "STELLAR" ? (
            <div className="space-y-1.5">
              <Label htmlFor="withdraw-memo">Memo (optional)</Label>
              <Input
                id="withdraw-memo"
                className="font-mono"
                value={memo}
                onChange={(e) => setMemo(e.target.value)}
                aria-invalid={!!memoNote}
              />
              <p className="text-xs text-muted-foreground">
                Most exchanges require one. Digits are sent as a memo id, anything else as text.
              </p>
              {memoNote ? <p className="text-xs text-status-danger">{memoNote}</p> : null}
            </div>
          ) : null}

          {problems.length || error ? (
            <ul
              role="alert"
              className="space-y-1 rounded-lg bg-status-danger/10 p-3 text-status-danger"
            >
              {[...problems, ...(error ? [error] : [])].map((p) => (
                <li key={p} className="flex gap-2">
                  <AlertTriangle className="mt-0.5 size-4 shrink-0" /> {p}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {step === "review" && wallet ? (
        <div className="space-y-3 text-sm">
          <p className="text-base">
            Send{" "}
            <strong>
              {amount} {USDC}
            </strong>{" "}
            to <span className="font-mono">{truncateMiddle(address.trim(), 8, 6)}</span> on{" "}
            {chainName(wallet.chain)}.
          </p>
          {memo.trim() ? (
            <p>
              Memo: <span className="font-mono">{memo.trim()}</span>
            </p>
          ) : null}
          <p className="text-muted-foreground">
            Withdrawals can&apos;t be undone. Check the address and network.
          </p>
        </div>
      ) : null}

      {step === "done" ? (
        <p className="flex items-center gap-2 text-sm">
          <CheckCircle2 className="size-5 text-status-success" /> Sent. It shows as Pending in your
          history until the chain confirms it.
        </p>
      ) : null}
    </Modal>
  );
}
