import { cn } from "@/lib/utils";

import { ChainLogo } from "./chain-logo";

/** Group the integer part of a decimal string without parsing it as a number (D-85). */
export function formatDecimal(value: string): string {
  const negative = value.startsWith("-");
  const [whole, fraction] = (negative ? value.slice(1) : value).split(".");
  const grouped = (whole || "0").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${negative ? "-" : ""}${grouped}${fraction ? `.${fraction}` : ""}`;
}

/** "2.50 USDC", optionally with the chain's logo. Amounts are the backend's strings. */
export function Money({
  amount,
  token,
  chain,
  className,
}: {
  amount: string;
  token: string;
  chain?: string | null;
  className?: string;
}) {
  return (
    <span className={cn("tabular inline-flex items-center gap-1.5 whitespace-nowrap", className)}>
      {chain ? <ChainLogo chain={chain} size={14} /> : null}
      <span>{formatDecimal(amount)}</span>
      <span className="text-muted-foreground">{token}</span>
    </span>
  );
}
