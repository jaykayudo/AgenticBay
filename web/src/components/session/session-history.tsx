"use client";

import Link from "next/link";
import { useState } from "react";

import {
  Avatar,
  EmptyState,
  ErrorState,
  Money,
  PageHeader,
  Pagination,
  Skeleton,
  timeAgo,
} from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { useSessionsList } from "@/lib/api/queries";
import { cn } from "@/lib/utils";

const PAGE_SIZE = 20;
const PHASE: Record<string, { label: string; tone: string }> = {
  STARTED: { label: "Searching", tone: "bg-status-info/12 text-status-info" },
  CONNECTED: { label: "Connected", tone: "bg-status-info/12 text-status-info" },
  IN_JOB: { label: "Job running", tone: "bg-status-warning/14 text-status-warning" },
  CLOSED: { label: "Closed", tone: "bg-status-muted/14 text-status-muted" },
};

/** Every session, newest first, with its agent, jobs and what was paid (FE-04). */
export function SessionHistory() {
  const [page, setPage] = useState(1);
  const list = useSessionsList(page, PAGE_SIZE);
  return (
    <div className="space-y-6">
      <PageHeader
        title="Session history"
        description="Every conversation with your agent."
        actions={
          <Link href="/user-dashboard/sessions?new=1" className={buttonVariants()}>
            New session
          </Link>
        }
      />
      {list.isPending ? (
        <Skeleton className="h-64 rounded-2xl" />
      ) : list.isError ? (
        <ErrorState message={errorMessage(list.error)} onRetry={() => list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <EmptyState
          title="No sessions yet"
          description="Start one and your agent gets to work."
          action={
            <Link href="/user-dashboard/sessions?new=1" className={buttonVariants()}>
              Start a session
            </Link>
          }
        />
      ) : (
        <>
          <ul className="divide-y rounded-2xl border">
            {list.data.items.map((s) => {
              const phase = PHASE[s.phase] ?? PHASE.CLOSED;
              return (
                <li key={s.id}>
                  <Link
                    href={`/user-dashboard/sessions/${s.id}`}
                    className="flex flex-wrap items-center gap-4 px-4 py-3.5 hover:bg-muted/50"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-medium">{s.title}</p>
                      <p className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        {s.agent ? (
                          <span className="inline-flex items-center gap-1.5">
                            <Avatar name={s.agent.name} src={s.agent.avatarUrl} size={16} />{" "}
                            {s.agent.name}
                          </span>
                        ) : (
                          <span>No agent yet</span>
                        )}
                        <span>
                          · {s.jobCount} {s.jobCount === 1 ? "job" : "jobs"}
                        </span>
                        <span>· {timeAgo(s.createdAt)}</span>
                      </p>
                    </div>
                    <span className="flex flex-col items-end gap-1 text-sm">
                      {(s.totalPaid ?? []).map((t) => (
                        <Money
                          key={`${t.chain}-${t.token}`}
                          amount={t.amount}
                          token={t.token}
                          chain={t.chain}
                        />
                      ))}
                    </span>
                    <span
                      className={cn("rounded-full px-2.5 py-0.5 text-xs font-semibold", phase.tone)}
                    >
                      {phase.label}
                    </span>
                  </Link>
                </li>
              );
            })}
          </ul>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={list.data.meta.total}
            onPageChange={setPage}
          />
        </>
      )}
    </div>
  );
}
