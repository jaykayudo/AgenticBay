import { cn } from "@/lib/utils";

/**
 * "Data provided by CoinMarketCap.com", linked: shown wherever a price-derived number
 * appears (Phase 20, D-128). Prices are estimates for display; they never move money.
 */
export function CmcAttribution({ className }: { className?: string }) {
  return (
    <p className={cn("text-xs text-muted-foreground", className)}>
      <a
        href="https://coinmarketcap.com/"
        target="_blank"
        rel="noreferrer"
        className="hover:underline"
      >
        Data provided by CoinMarketCap.com
      </a>
    </p>
  );
}

/** "≈ $6.30" under an amount; nothing when there's no fresh price (never a guess). */
export function UsdHint({
  usd,
  className,
}: {
  usd: string | null | undefined;
  className?: string;
}) {
  if (usd === null || usd === undefined) return null;
  return (
    <span className={cn("tabular block text-xs text-muted-foreground", className)}>≈ ${usd}</span>
  );
}
