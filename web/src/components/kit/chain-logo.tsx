import { cn } from "@/lib/utils";

const NAMES: Record<string, string> = { ARC: "Arc", SOLANA: "Solana", STELLAR: "Stellar" };

/** Local chain marks in public/chains (D-82); a monogram for anything else. */
export function ChainLogo({
  chain,
  size = 20,
  className,
}: {
  chain: string;
  size?: number;
  className?: string;
}) {
  const key = chain.toUpperCase();
  const name = NAMES[key] ?? chain;
  if (!NAMES[key]) {
    return (
      <span
        role="img"
        aria-label={name}
        style={{ width: size, height: size, fontSize: size * 0.5 }}
        className={cn(
          "inline-flex items-center justify-center rounded-full bg-muted font-semibold",
          className
        )}
      >
        {name.slice(0, 1)}
      </span>
    );
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element -- tiny local SVGs
    <img
      src={`/chains/${key.toLowerCase()}.svg`}
      alt={name}
      width={size}
      height={size}
      className={cn("inline-block shrink-0 rounded-full", className)}
    />
  );
}

export function chainName(chain: string): string {
  return NAMES[chain.toUpperCase()] ?? chain;
}
