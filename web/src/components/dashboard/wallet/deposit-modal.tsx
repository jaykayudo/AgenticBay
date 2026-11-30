"use client";

import { AlertTriangle } from "lucide-react";
import { useState } from "react";

import { Address, ChainLogo, Modal, QrCode, chainName, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { simulator } from "@/lib/api/queries";
import { isDecimal } from "@/lib/decimal";

import { type ChainId, type PlatformWallet, USDC } from "./common";

/** Deposit: pick the asset (on the wallet page), then its address, QR and warnings.
 * In DEMO, Simulate deposit sends test USDC to it. */
export function DepositModal({
  open,
  onOpenChange,
  wallets,
  wallet: fixed,
  demo,
  onDeposited,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  wallets: PlatformWallet[];
  /** On a token page: that wallet, no picker */
  wallet?: PlatformWallet;
  demo: boolean;
  onDeposited?: () => void;
}) {
  const [picked, setPicked] = useState<string | null>(null);
  const [amount, setAmount] = useState("10");
  const [busy, setBusy] = useState(false);
  const wallet = fixed ?? wallets.find((w) => w.id === picked);

  const close = (next: boolean) => {
    if (!next) setPicked(null);
    onOpenChange(next);
  };

  return (
    <Modal
      open={open}
      onOpenChange={close}
      title={wallet ? `Deposit ${USDC} on ${chainName(wallet.chain)}` : "Deposit"}
    >
      {!wallet ? (
        wallets.length === 0 ? (
          <p className="text-sm text-muted-foreground">Create a wallet on a chain first.</p>
        ) : (
          <ul className="space-y-2" aria-label="Choose an asset">
            {wallets.map((w) => (
              <li key={w.id}>
                <button
                  type="button"
                  onClick={() => setPicked(w.id)}
                  className="flex w-full items-center gap-3 rounded-lg border px-3 py-2.5 text-left hover:bg-muted/50"
                >
                  <ChainLogo chain={w.chain} />
                  <span className="flex-1 font-medium">
                    {USDC} <span className="text-muted-foreground">on {chainName(w.chain)}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )
      ) : (
        <div className="space-y-4 text-sm">
          <div className="flex flex-col items-center gap-3">
            <QrCode value={wallet.address} label={`${chainName(wallet.chain)} deposit address`} />
            <Address value={wallet.address} />
          </div>
          <ul className="space-y-1.5 rounded-lg bg-status-warning/10 p-3">
            <li className="flex gap-2">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-status-warning" />
              Send only {USDC} on {chainName(wallet.chain)}. Anything else, or another network, may
              be lost.
            </li>
            {wallet.chain === "STELLAR" ? (
              <li className="pl-6">No memo needed: this address is yours alone.</li>
            ) : null}
            {wallet.activationStatus !== "ACTIVE" ? (
              <li className="pl-6">
                This wallet isn&apos;t active yet: activate it first, or the deposit can&apos;t
                arrive.
              </li>
            ) : null}
          </ul>
          {demo ? (
            <div className="flex items-end gap-2 border-t pt-4">
              <label className="flex-1 space-y-1">
                <span className="text-xs text-muted-foreground">Test amount</span>
                <Input
                  value={amount}
                  onChange={(e) => setAmount(e.target.value)}
                  inputMode="decimal"
                />
              </label>
              <Button
                variant="outline"
                disabled={busy || !isDecimal(amount)}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await simulator().deposit({
                      chain: wallet.chain as ChainId,
                      to_address: wallet.address,
                      amount,
                    });
                    toast.success("Simulated deposit sent");
                    onDeposited?.();
                  } catch (err) {
                    toast.error(errorMessage(err));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Simulate deposit
              </Button>
            </div>
          ) : null}
        </div>
      )}
    </Modal>
  );
}
