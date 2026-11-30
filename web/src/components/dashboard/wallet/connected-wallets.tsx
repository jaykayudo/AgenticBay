"use client";

import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { Address, ChainLogo, ConfirmDialog, chainName, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { useWalletActions } from "@/lib/api/queries";
import { adapterFor, connectWallet, forgetWallet } from "@/lib/wallets";

import { formatDate } from "../format";

import type { ChainInfo, ConnectedAddress } from "./common";

/** The user's own wallets (connected and proved), per chain: connect another, remove. */
export function ConnectedWallets({
  connected,
  chains,
}: {
  connected: ConnectedAddress[];
  chains: ChainInfo[];
}) {
  const actions = useWalletActions();
  const [removing, setRemoving] = useState<ConnectedAddress | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const connect = async (info: ChainInfo) => {
    setBusy(info.chain);
    try {
      await connectWallet(info);
      await actions.refreshAll();
      toast.success("Wallet connected");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <section aria-labelledby="own-wallets" className="space-y-3">
      <div>
        <h2 id="own-wallets" className="font-display text-lg font-semibold">
          Your own wallets
        </h2>
        <p className="text-sm text-muted-foreground">
          Wallets you connected and proved are yours. Refunds of payments made from them go back
          there.
        </p>
      </div>
      <ul className="divide-y rounded-lg border">
        {chains.map((info) => {
          const mine = connected.filter((c) => c.chain === info.chain);
          let label = "";
          try {
            label = adapterFor(info.chain).label;
          } catch {
            label = "";
          }
          return (
            <li key={info.chain} className="space-y-2 px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-medium">
                  <ChainLogo chain={info.chain} /> {chainName(info.chain)}
                </span>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy === info.chain}
                  onClick={() => connect(info)}
                  title={label || undefined}
                >
                  <Plus /> {mine.length ? "Connect another" : "Connect"}
                </Button>
              </div>
              {mine.length ? (
                <ul className="space-y-1">
                  {mine.map((c) => (
                    <li
                      key={c.id}
                      className="flex flex-wrap items-center justify-between gap-2 text-sm"
                    >
                      <Address value={c.address} />
                      <span className="flex items-center gap-2 text-xs text-muted-foreground">
                        {c.verifiedAt ? `Connected ${formatDate(c.verifiedAt)}` : null}
                        <button
                          type="button"
                          aria-label={`Remove ${c.address}`}
                          onClick={() => setRemoving(c)}
                          className="inline-flex size-7 items-center justify-center rounded-md hover:bg-muted hover:text-status-danger"
                        >
                          <Trash2 className="size-4" />
                        </button>
                      </span>
                    </li>
                  ))}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ul>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title="Remove this wallet?"
        description="It stays on the chain; we just stop treating it as yours. Connect it again any time."
        confirmLabel="Remove"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          try {
            await actions.disconnect(removing.id);
            forgetWallet(removing.chain, removing.address);
            toast.success("Wallet removed");
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      />
    </section>
  );
}
