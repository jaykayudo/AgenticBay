import { Check, Minus } from "lucide-react";

import { cn } from "@/lib/utils";

export type StepState = "done" | "current" | "upcoming" | "skipped";
export type Step = { id: string; label: string; state: StepState; time?: string | null };

/**
 * Progress through fixed steps: horizontal from `sm`, vertical on phones. Done steps
 * are ticked, the current one ringed, skipped ones dashed.
 */
export function Stepper({
  steps,
  className,
  tone = "primary",
}: {
  steps: Step[];
  className?: string;
  /** "danger" colours the current step (a dispute, a failure) */
  tone?: "primary" | "danger";
}) {
  return (
    <ol className={cn("flex flex-col gap-3 sm:flex-row sm:gap-0", className)} aria-label="Progress">
      {steps.map((step, index) => {
        const last = index === steps.length - 1;
        return (
          <li
            key={step.id}
            data-state={step.state}
            aria-current={step.state === "current" ? "step" : undefined}
            className="relative flex items-start gap-3 sm:flex-1 sm:flex-col sm:items-center sm:gap-2 sm:text-center"
          >
            {!last ? (
              <span
                aria-hidden
                className={cn(
                  "absolute top-7 left-[13px] h-[calc(100%-0.25rem)] w-px sm:top-[13px] sm:left-[calc(50%+16px)] sm:h-px sm:w-[calc(100%-32px)]",
                  step.state === "done" ? "bg-primary" : "bg-border",
                  step.state === "skipped" &&
                    "border-l border-dashed bg-transparent sm:border-t sm:border-l-0"
                )}
              />
            ) : null}
            <span
              aria-hidden
              className={cn(
                "relative z-10 flex size-7 shrink-0 items-center justify-center rounded-full border text-xs font-semibold",
                step.state === "done" && "border-primary bg-primary text-primary-foreground",
                step.state === "current" &&
                  (tone === "danger"
                    ? "border-status-danger bg-status-danger/10 text-status-danger ring-4 ring-status-danger/15"
                    : "border-primary bg-background text-primary ring-4 ring-primary/15"),
                step.state === "upcoming" && "bg-background text-muted-foreground",
                step.state === "skipped" && "border-dashed bg-background text-muted-foreground"
              )}
            >
              {step.state === "done" ? (
                <Check className="size-3.5" />
              ) : step.state === "skipped" ? (
                <Minus className="size-3.5" />
              ) : (
                index + 1
              )}
            </span>
            <span className="min-w-0 pt-0.5 sm:pt-0">
              <span
                className={cn(
                  "block text-sm font-medium",
                  (step.state === "upcoming" || step.state === "skipped") && "text-muted-foreground"
                )}
              >
                {step.label}
                <span className="sr-only">
                  {` (${step.state === "current" ? "in progress" : step.state})`}
                </span>
              </span>
              {step.time ? (
                <span className="block text-xs text-muted-foreground">{step.time}</span>
              ) : null}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
