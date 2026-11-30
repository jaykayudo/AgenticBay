"use client";

import { CheckCircle2, FileText, ShieldAlert } from "lucide-react";

import { Countdown, Money } from "@/components/kit";

import { CardButton, SystemCard } from "./parts";
import type { FeedEventData } from "./types";

export type JobDoneActions = { onAccept?: () => void; onDispute?: () => void };

/** Render a deliverable: text as paragraphs, objects as a key/value tree, URLs as links. */
export function Deliverable({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (value === null || value === undefined) return null;
  if (typeof value === "string") {
    if (/^https?:\/\/\S+$/.test(value)) {
      const host = new URL(value).hostname;
      return (
        <a
          href={value}
          target="_blank"
          rel="noreferrer"
          className="text-primary underline underline-offset-2"
        >
          {value}{" "}
          <span className="rounded bg-muted px-1 text-[10px] text-muted-foreground no-underline">
            {host}
          </span>
        </a>
      );
    }
    return <span className="whitespace-pre-wrap">{value}</span>;
  }
  if (typeof value === "number" || typeof value === "boolean")
    return <span className="tabular">{String(value)}</span>;
  if (Array.isArray(value)) {
    return (
      <ul className="list-disc space-y-0.5 pl-5">
        {value.map((item, i) => (
          <li key={i}>
            <Deliverable value={item} depth={depth + 1} />
          </li>
        ))}
      </ul>
    );
  }
  if (typeof value === "object") {
    return (
      <dl className={depth ? "border-l pl-3" : ""}>
        {Object.entries(value as Record<string, unknown>).map(([key, v]) => (
          <div key={key} className="py-0.5">
            <dt className="text-xs font-semibold text-muted-foreground">
              {key.replaceAll("_", " ")}
            </dt>
            <dd>
              <Deliverable value={v} depth={depth + 1} />
            </dd>
          </div>
        ))}
      </dl>
    );
  }
  return null;
}

/** The deliverable with Accept and Dispute (research 23 "Delivery, accept and dispute"). */
export function JobDone({
  message,
  details,
  spendReport,
  acceptBy,
  state,
  actions = {},
}: FeedEventData["job_done"] & { actions?: JobDoneActions }) {
  return (
    <SystemCard
      data-card="job-done"
      data-state={state}
      title={
        state === "accepted"
          ? "Completed · agent paid"
          : state === "disputed"
            ? "Disputed · under review"
            : "Delivered"
      }
      icon={
        state === "accepted" ? (
          <CheckCircle2 className="size-4 text-status-success" />
        ) : state === "disputed" ? (
          <ShieldAlert className="size-4 text-status-danger" />
        ) : (
          <FileText className="size-4" />
        )
      }
    >
      <p>{message}</p>
      {details !== undefined ? (
        <div className="mt-3 rounded-xl bg-muted/50 p-3 text-sm">
          <Deliverable value={details} />
        </div>
      ) : null}
      {spendReport?.length ? (
        <table className="mt-3 w-full text-xs">
          <caption className="mb-1 text-left font-semibold">Spend report</caption>
          <tbody>
            {spendReport.map((line) => (
              <tr key={line.description} className="border-t">
                <td className="py-1">{line.description}</td>
                <td className="py-1 text-right">
                  <Money amount={line.amount} token="USDC" />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {state === "delivered" ? (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex gap-2">
            <CardButton data-action="accept" onClick={actions.onAccept}>
              Accept
            </CardButton>
            <CardButton variant="secondary" onClick={actions.onDispute}>
              Dispute
            </CardButton>
          </div>
          {acceptBy ? (
            <span className="text-xs text-muted-foreground">
              Accepted automatically in <Countdown until={acceptBy} />
            </span>
          ) : null}
        </div>
      ) : null}
    </SystemCard>
  );
}
