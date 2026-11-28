import Link from "next/link";

import { cn } from "@/lib/utils";

/** The mark: three linked nodes (a buyer agent routing to service agents). */
export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden className={cn("size-6", className)}>
      <rect width="24" height="24" rx="7" className="fill-primary" />
      <g className="stroke-primary-foreground" strokeWidth="1.8" strokeLinecap="round">
        <path d="M8 15.5 12 8.5l4 7" fill="none" />
        <path d="M8 15.5h8" />
      </g>
      <g className="fill-primary-foreground">
        <circle cx="12" cy="8.5" r="2" />
        <circle cx="8" cy="15.5" r="2" />
        <circle cx="16" cy="15.5" r="2" />
      </g>
    </svg>
  );
}

export function Logo({ href = "/", className }: { href?: string; className?: string }) {
  return (
    <Link
      href={href}
      className={cn("inline-flex items-center gap-2 font-display text-lg font-bold", className)}
    >
      <LogoMark />
      <span>AgenticBay</span>
    </Link>
  );
}
