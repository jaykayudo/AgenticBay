"use client";

import { AlertTriangle, Download, KeyRound, RefreshCw } from "lucide-react";
import { useState } from "react";

import { Address, ChainLogo, CopyButton, StatusBadge, chainName, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { type PayoutAddress, useAgentActions } from "@/lib/api/owner";
import { type GeneratedKey, downloadKeyFile, generatePayoutKey } from "@/lib/wallets/keygen";

/** What makes each chain's address able to receive USDC (R-07). */
export const READINESS_HELP: Record<string, string> = {
  ARC: "Any Arc address can receive USDC.",
  SOLANA:
    "The address needs a USDC token account: send it a little SOL and any USDC, or open the account from your wallet.",
  STELLAR:
    "The account must exist (send it at least 2 XLM) and trust USDC (add the USDC trustline in your wallet).",
};

/**
 * Set a chain's payout address: paste one, or generate one here (D-36). A generated
 * secret is shown once, with copy and download; the owner confirms they saved it.
 * Only the address is sent.
 */
export function PayoutEditor({
  agentId,
  chain,
  current,
  onDone,
  onCancel,
}: {
  agentId: string;
  chain: string;
  /** Replace this address (Edit); otherwise add one */
  current?: PayoutAddress;
  onDone: (address: PayoutAddress) => void;
  onCancel?: () => void;
}) {
  const actions = useAgentActions();
  const [mode, setMode] = useState<"paste" | "generate">("paste");
  const [pasted, setPasted] = useState("");
  const [generated, setGenerated] = useState<GeneratedKey | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  const address = mode === "paste" ? pasted.trim() : (generated?.address ?? "");
  const ready = mode === "paste" ? address.length > 0 : !!generated && saved;

  const save = async () => {
    setBusy(true);
    try {
      const fromBrowser = mode === "generate";
      const result = current
        ? await actions.replacePayout(agentId, current.id, address, fromBrowser)
        : await actions.addPayout(agentId, chain, address, fromBrowser);
      onDone(result);
      setGenerated(null);
      setPasted("");
      setSaved(false);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 rounded-lg border bg-card p-3 text-sm" data-payout-editor={chain}>
      <div className="flex flex-wrap items-center gap-2">
        <ChainLogo chain={chain} />
        <span className="font-medium">{chainName(chain)} payout address</span>
        <div
          className="ml-auto inline-flex rounded-lg border p-0.5"
          role="radiogroup"
          aria-label="How"
        >
          {(["paste", "generate"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={mode === m}
              onClick={() => setMode(m)}
              className="rounded-md px-2.5 py-0.5 text-xs aria-checked:bg-primary aria-checked:text-primary-foreground"
            >
              {m === "paste" ? "Paste" : "Generate"}
            </button>
          ))}
        </div>
      </div>

      {mode === "paste" ? (
        <Input
          aria-label={`${chainName(chain)} address`}
          placeholder={`Your ${chainName(chain)} address`}
          value={pasted}
          onChange={(e) => setPasted(e.target.value)}
          className="font-mono"
        />
      ) : generated ? (
        <div className="space-y-2 rounded-lg border border-status-warning/40 bg-status-warning/5 p-3">
          <p className="flex items-center gap-2 font-medium">
            <KeyRound className="size-4" /> Save the secret now: it&apos;s shown only once
          </p>
          <div>
            <p className="text-xs text-muted-foreground">Address</p>
            <Address value={generated.address} />
          </div>
          <div>
            <p className="text-xs text-muted-foreground">{generated.secretLabel}</p>
            <p className="flex items-center gap-1 font-mono text-xs break-all" data-secret>
              {generated.secret}
              <CopyButton value={generated.secret} label="Copy secret" />
            </p>
          </div>
          <Button size="sm" variant="outline" onClick={() => downloadKeyFile(generated.file)}>
            <Download /> Download as a file
          </Button>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={saved}
              onChange={(e) => setSaved(e.target.checked)}
              className="size-4 accent-primary"
            />
            I saved the secret somewhere safe
          </label>
          <p className="text-xs text-muted-foreground">
            We never see it: only the address is sent. Without the secret, nobody (us included) can
            move what&apos;s paid to it.
          </p>
        </div>
      ) : (
        <Button
          size="sm"
          variant="outline"
          onClick={async () => {
            try {
              setGenerated(await generatePayoutKey(chain));
            } catch (err) {
              toast.error(errorMessage(err));
            }
          }}
        >
          <KeyRound /> Generate a new {chainName(chain)} address
        </Button>
      )}

      <p className="flex gap-2 text-xs text-muted-foreground">
        <AlertTriangle className="size-3.5 shrink-0 text-status-warning" />
        Payouts go to this address. A wrong address, or one you can&apos;t access, loses them.{" "}
        {READINESS_HELP[chain] ?? ""}
      </p>
      <div className="flex justify-end gap-2">
        {onCancel ? (
          <Button size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
        <Button size="sm" disabled={!ready || busy} onClick={save}>
          {current ? "Replace address" : "Save address"}
        </Button>
      </div>
    </div>
  );
}

/** A saved address with its readiness and Recheck. */
export function PayoutStatus({
  agentId,
  payout,
  onChange,
  children,
}: {
  agentId: string;
  payout: PayoutAddress;
  onChange?: (payout: PayoutAddress) => void;
  children?: React.ReactNode;
}) {
  const actions = useAgentActions();
  const [busy, setBusy] = useState(false);
  const ready = payout.readinessStatus === "READY";
  return (
    <div className="space-y-1 text-sm" data-payout={payout.chain} data-ready={ready}>
      <div className="flex flex-wrap items-center gap-2">
        <ChainLogo chain={payout.chain} />
        <span className="font-medium">{chainName(payout.chain)}</span>
        <Address value={payout.address} />
        <StatusBadge kind="readiness" status={payout.readinessStatus} />
        <span className="ml-auto flex items-center gap-1">
          <Button
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                onChange?.(await actions.recheckPayout(agentId, payout.id));
              } catch (err) {
                toast.error(errorMessage(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            <RefreshCw className={busy ? "animate-spin" : undefined} /> Recheck
          </Button>
          {children}
        </span>
      </div>
      {!ready ? (
        <p className="text-xs text-status-warning">
          Not ready: {payout.readinessDetail || "not checked yet"}.{" "}
          {READINESS_HELP[payout.chain] ?? ""}
        </p>
      ) : null}
    </div>
  );
}
