import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Link2,
  LogOut,
  Search,
  Sparkles,
  XCircle,
} from "lucide-react";
import Link from "next/link";

import { cn } from "@/lib/utils";

import type { FeedEventData } from "./types";

/** The user's own message: a right-aligned bubble. */
export function UserMessage({ text }: FeedEventData["user_message"]) {
  return (
    <div className="ml-auto max-w-[80%] rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-sm text-primary-foreground shadow-xs">
      {text}
    </div>
  );
}

/** The user agent's reply: left-aligned; warnings and errors are tinted. */
export function AgentMessage({ text, level = "info" }: FeedEventData["agent_message"]) {
  return (
    <div className="flex max-w-[85%] items-start gap-2.5">
      <AgentAvatar />
      <div
        className={cn(
          "rounded-2xl rounded-tl-md border px-4 py-2.5 text-sm",
          level === "info" && "bg-card",
          level === "warning" && "border-status-warning/30 bg-status-warning/8",
          level === "error" && "border-status-danger/30 bg-status-danger/8"
        )}
      >
        {text}
      </div>
    </div>
  );
}

export function AgentAvatar() {
  return (
    <span
      role="img"
      aria-label="Your agent"
      className="mt-0.5 inline-flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/12 text-primary"
    >
      <Sparkles className="size-3.5" />
    </span>
  );
}

/** A typing shimmer while the agent works (socket only, never stored). */
export function AgentThinking() {
  return (
    <div className="flex items-center gap-2.5" role="status" aria-label="Your agent is working">
      <AgentAvatar />
      <span className="flex gap-1 rounded-2xl border bg-card px-4 py-3">
        {[0, 1, 2].map((i) => (
          <span
            key={i}
            className="size-1.5 animate-bounce rounded-full bg-muted-foreground/60"
            style={{ animationDelay: `${i * 120}ms` }}
          />
        ))}
      </span>
    </div>
  );
}

const STEP_ICON = {
  search: Search,
  connect: Link2,
  service: ArrowRight,
  accept: CheckCircle2,
  cancel: XCircle,
  dispute: AlertTriangle,
  close: LogOut,
} as const;

/** What the user agent sent on the user's behalf: drawn on the user's side, labelled. */
export function StepSent({ step, label, arguments: args }: FeedEventData["step_sent"]) {
  const Icon = STEP_ICON[step];
  return (
    <div className="ml-auto max-w-[85%] text-right">
      <p className="mb-1 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
        Your agent
      </p>
      <div className="inline-flex flex-col items-start gap-2 rounded-xl border border-dashed bg-muted/40 px-3 py-2 text-left text-sm">
        <span className="flex items-center gap-2">
          <Icon className="size-4 text-primary" />
          {label}
        </span>
        {args?.length ? (
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
            {args.map((a) => (
              <div key={a.label} className="contents">
                <dt className="text-muted-foreground">{a.label}</dt>
                <dd className="font-medium">{a.secret ? "••••••" : a.value}</dd>
              </div>
            ))}
          </dl>
        ) : null}
      </div>
    </div>
  );
}

const TONE = {
  info: "text-status-info",
  success: "text-status-success",
  warning: "text-status-warning",
  danger: "text-status-danger",
  muted: "text-muted-foreground",
} as const;

/** A one-line job status ("Job #2 started", "Cancelled · refund on its way"). */
export function JobUpdate({ text, tone = "info" }: FeedEventData["job_update"]) {
  return (
    <p className="flex items-center gap-2 text-sm">
      <span className={cn("size-2 rounded-full bg-current", TONE[tone])} aria-hidden />
      <span>{text}</span>
    </p>
  );
}

export function ErrorLine({ message }: FeedEventData["error"]) {
  return (
    <p role="alert" className="flex items-center gap-2 text-sm text-status-danger">
      <AlertTriangle className="size-4" />
      {message}
    </p>
  );
}

export function SessionRedirect({ href, reason }: FeedEventData["session_redirect"]) {
  return (
    <p className="text-sm text-muted-foreground">
      {reason}{" "}
      <Link href={href} className="font-medium text-primary underline underline-offset-2">
        Continued in a new session →
      </Link>
    </p>
  );
}

export function SessionClosed({ reason }: FeedEventData["session_closed"]) {
  return (
    <div className="flex items-center gap-3 py-2 text-xs text-muted-foreground">
      <span className="h-px flex-1 bg-border" />
      Session closed · {reason}
      <span className="h-px flex-1 bg-border" />
    </div>
  );
}
