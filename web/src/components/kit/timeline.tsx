import { cn } from "@/lib/utils";

import type { Tone } from "./status-badge";

export type TimelineItem = {
  id: string;
  title: string;
  description?: React.ReactNode;
  time?: string;
  tone?: Tone;
};

const DOT: Record<Tone, string> = {
  success: "bg-status-success",
  warning: "bg-status-warning",
  danger: "bg-status-danger",
  info: "bg-status-info",
  muted: "bg-status-muted",
};

/** A vertical list of events, newest last. */
export function Timeline({ items, className }: { items: TimelineItem[]; className?: string }) {
  return (
    <ol className={cn("relative space-y-5 border-l pl-5", className)}>
      {items.map((item) => (
        <li key={item.id} className="relative">
          <span
            aria-hidden
            className={cn(
              "absolute top-1.5 -left-[25px] size-2.5 rounded-full ring-4 ring-background",
              DOT[item.tone ?? "muted"]
            )}
          />
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <p className="font-medium">{item.title}</p>
            {item.time ? <time className="text-xs text-muted-foreground">{item.time}</time> : null}
          </div>
          {item.description ? (
            <div className="mt-0.5 text-sm text-muted-foreground">{item.description}</div>
          ) : null}
        </li>
      ))}
    </ol>
  );
}
