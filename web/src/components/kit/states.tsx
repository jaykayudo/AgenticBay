import { AlertTriangle, Inbox } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** Nothing here yet: an icon, a line of copy and an optional action. */
export function EmptyState({
  title,
  description,
  action,
  icon,
  className,
}: {
  title: string;
  description?: string;
  action?: React.ReactNode;
  icon?: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed px-6 py-12 text-center",
        className
      )}
    >
      <div className="mb-1 text-muted-foreground">{icon ?? <Inbox className="size-8" />}</div>
      <p className="font-display text-lg font-semibold">{title}</p>
      {description ? <p className="max-w-sm text-sm text-muted-foreground">{description}</p> : null}
      {action ? <div className="mt-3">{action}</div> : null}
    </div>
  );
}

/** Loading failed: the message and a retry. */
export function ErrorState({
  message = "Something went wrong.",
  onRetry,
  className,
}: {
  message?: string;
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col items-center gap-2 rounded-xl border border-status-danger/30 bg-status-danger/5 px-6 py-10 text-center",
        className
      )}
    >
      <AlertTriangle className="size-7 text-status-danger" />
      <p className="text-sm">{message}</p>
      {onRetry ? (
        <Button variant="outline" size="sm" onClick={onRetry} className="mt-2">
          Try again
        </Button>
      ) : null}
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cn("animate-pulse rounded-md bg-muted", className)} />;
}

/** A page that isn't built yet, so navigation is complete from day one. */
export function ComingSoon({ title }: { title: string }) {
  return (
    <EmptyState
      title={`${title} is coming in a later phase`}
      description="This page is part of the plan and will appear here soon."
    />
  );
}
