import { cn } from "@/lib/utils";

/** A card on the system side (orchestrator results), full feed width. */
export function SystemCard({
  title,
  icon,
  aside,
  children,
  className,
  ...rest
}: {
  title?: React.ReactNode;
  icon?: React.ReactNode;
  aside?: React.ReactNode;
  children?: React.ReactNode;
  className?: string;
} & Omit<React.HTMLAttributes<HTMLDivElement>, "title">) {
  return (
    <div
      className={cn("w-full max-w-xl rounded-2xl border bg-card p-4 text-sm shadow-xs", className)}
      {...rest}
    >
      {title || aside ? (
        <div className="mb-3 flex items-center justify-between gap-3">
          <p className="flex items-center gap-2 font-semibold">
            {icon ? <span className="text-muted-foreground">{icon}</span> : null}
            {title}
          </p>
          {aside}
        </div>
      ) : null}
      {children}
    </div>
  );
}

/** Small full-width label above a group of cards for one job. */
export function JobHeader({ label, action }: { label: string; action?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-3 py-1 text-xs font-semibold tracking-wide text-muted-foreground uppercase">
      <span className="h-px flex-1 bg-border" />
      {label}
      {action}
      <span className="h-px flex-1 bg-border" />
    </div>
  );
}

/** A primary or secondary button inside a card (plain buttons so fixtures stay pure). */
export function CardButton({
  variant = "primary",
  busy,
  className,
  children,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost";
  busy?: boolean;
}) {
  return (
    <button
      type="button"
      className={cn(
        "inline-flex h-8 items-center justify-center gap-1.5 rounded-lg px-3 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60",
        variant === "primary" && "bg-primary text-primary-foreground hover:bg-primary/90",
        variant === "secondary" && "border bg-background hover:bg-muted",
        variant === "ghost" && "text-muted-foreground hover:bg-muted hover:text-foreground",
        className
      )}
      {...props}
    >
      {busy ? <Spinner /> : null}
      {children}
    </button>
  );
}

export function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        "inline-block size-3.5 animate-spin rounded-full border-2 border-current border-r-transparent",
        className
      )}
    />
  );
}

/** "40" / "40 – 80" / "Quoted" from a price range. */
export function priceLabel(
  range:
    | { min?: string | null; max?: string | null; token: string; quoted: boolean }
    | null
    | undefined
): string {
  if (!range || (!range.min && !range.quoted)) return "—";
  if (!range.min) return "Quoted";
  const span = range.min === range.max || !range.max ? range.min : `${range.min} – ${range.max}`;
  return `${span} ${range.token}${range.quoted ? " · or quoted" : ""}`;
}
