"use client";

import { useState } from "react";

import { cn } from "@/lib/utils";

import { DateTime, JsonView } from "./kit";

export type TranscriptMessage = {
  seq: number;
  direction: string;
  kind: string;
  type: string;
  jobId: string | null;
  payload: Record<string, unknown>;
  createdAt: string;
  deliveredAt: string | null;
};

const SIDE: Record<string, string> = {
  USER_TO_UA: "User",
  UA_TO_USER: "User agent → user",
  UA_TO_ORC: "User agent",
  ORC_TO_UA: "Orchestrator → user agent",
  ORC_TO_SA: "Orchestrator → service",
  SA_TO_ORC: "Service agent",
};

function summary(payload: Record<string, unknown>): string {
  const data = (payload.data as Record<string, unknown> | undefined) ?? payload;
  const text = data.message ?? data.text ?? data.command ?? data.error_message ?? "";
  return typeof text === "string" ? text : JSON.stringify(text);
}

/** A session's messages, chat and protocol, in order; each opens to its payload. */
export function Transcript({ messages, jobId }: { messages: TranscriptMessage[]; jobId?: string }) {
  const [protocol, setProtocol] = useState(true);
  const shown = messages.filter(
    (m) => (protocol || m.kind !== "PROTOCOL") && (!jobId || !m.jobId || m.jobId === jobId)
  );
  return (
    <div className="space-y-2">
      <label className="flex items-center gap-1.5 text-muted-foreground">
        <input
          type="checkbox"
          className="accent-primary"
          checked={protocol}
          onChange={(e) => setProtocol(e.target.checked)}
        />
        Show protocol messages
      </label>
      {shown.length === 0 ? (
        <p className="text-muted-foreground">No messages.</p>
      ) : (
        <ol className="max-h-[36rem] space-y-1 overflow-auto pr-1" aria-label="Transcript">
          {shown.map((m) => (
            <li key={m.seq}>
              <details className="rounded-md border bg-card">
                <summary className="flex cursor-pointer flex-wrap items-baseline gap-x-2 px-2 py-1">
                  <span className="tabular text-xs text-muted-foreground">#{m.seq}</span>
                  <span
                    className={cn(
                      "text-xs font-semibold",
                      m.direction.startsWith("USER") || m.direction === "UA_TO_USER"
                        ? "text-primary"
                        : m.direction.includes("SA")
                          ? "text-status-warning"
                          : "text-muted-foreground"
                    )}
                  >
                    {SIDE[m.direction] ?? m.direction}
                  </span>
                  <code className="text-xs">{m.type}</code>
                  <span className="min-w-0 flex-1 truncate">{summary(m.payload)}</span>
                  <span className="text-xs text-muted-foreground">
                    <DateTime value={m.createdAt} />
                  </span>
                </summary>
                <div className="border-t p-2">
                  <JsonView value={m.payload} />
                </div>
              </details>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
