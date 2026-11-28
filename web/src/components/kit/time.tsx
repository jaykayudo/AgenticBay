"use client";

import { useEffect, useState } from "react";

function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

/** `1h 02m`, `4m 09s`, `12s`. */
export function formatDuration(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

/** Time left until `until`; `onDone` fires once it reaches zero. */
export function Countdown({
  until,
  onDone,
  className,
}: {
  until: string | number | Date;
  onDone?: () => void;
  className?: string;
}) {
  const now = useNow();
  const left = new Date(until).getTime() - now;
  useEffect(() => {
    if (left <= 0) onDone?.();
    // fire once when crossing zero
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [left <= 0]);
  return (
    <span className={`tabular ${className ?? ""}`} role="timer">
      {left > 0 ? formatDuration(left) : "0s"}
    </span>
  );
}

/** Time since `since`. */
export function Elapsed({
  since,
  className,
}: {
  since: string | number | Date;
  className?: string;
}) {
  const now = useNow();
  return (
    <span className={`tabular ${className ?? ""}`}>
      {formatDuration(now - new Date(since).getTime())}
    </span>
  );
}

/** "just now", "5 min ago", "3 h ago", then a date. */
export function timeAgo(when: string | number | Date, now = Date.now()): string {
  const diff = Math.max(0, now - new Date(when).getTime()) / 1000;
  if (diff < 45) return "just now";
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)} h ago`;
  if (diff < 7 * 86400) return `${Math.round(diff / 86400)} d ago`;
  return new Date(when).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/** A 60-second resend timer for code steps. */
export function useResendTimer(seconds = 60) {
  const [until, setUntil] = useState(() => Date.now() + seconds * 1000);
  const now = useNow();
  const left = Math.max(0, Math.ceil((until - now) / 1000));
  return { left, ready: left === 0, restart: () => setUntil(Date.now() + seconds * 1000) };
}
