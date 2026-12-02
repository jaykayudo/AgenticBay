"use client";

import { Check, Copy, ExternalLink } from "lucide-react";
import { useState } from "react";

import { cn } from "@/lib/utils";

/** `GABC…7XYZ`: keeps the start and the end. */
export function truncateMiddle(value: string, head = 6, tail = 4): string {
  return value.length <= head + tail + 1 ? value : `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function CopyButton({ value, label = "Copy" }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label={copied ? "Copied" : label}
      onClick={async () => {
        await navigator.clipboard.writeText(value);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
      className="inline-flex size-6 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
    >
      {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
    </button>
  );
}

/** A truncated address with copy and an optional explorer link; full value on hover. */
export function Address({
  value,
  href,
  className,
}: {
  value: string;
  href?: string | null;
  className?: string;
}) {
  return (
    <span
      className={cn("inline-flex items-center gap-1 font-mono text-sm", className)}
      title={value}
    >
      <span>{truncateMiddle(value)}</span>
      <CopyButton value={value} label="Copy address" />
      {href ? (
        <a
          href={href}
          target="_blank"
          rel="noreferrer"
          aria-label="Open in explorer"
          className="inline-flex size-6 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          <ExternalLink className="size-3.5" />
        </a>
      ) : null}
    </span>
  );
}

/** A transaction link from the chain's explorer template (`…{tx_hash}`). */
export function TxLink({ txHash, template }: { txHash: string; template?: string | null }) {
  const href = template ? template.replace("{tx_hash}", txHash) : null;
  return <Address value={txHash} href={href} />;
}
