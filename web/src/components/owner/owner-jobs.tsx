"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { formatDate, pageFrom } from "@/components/dashboard/format";
import {
  EmptyState,
  ErrorState,
  FilterButton,
  type FilterField,
  Money,
  PageHeader,
  Pagination,
  Skeleton,
  StatusBadge,
} from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { type OwnerJobsQuery, useOwnerAgents, useOwnerJobs } from "@/lib/api/owner";

const PAGE_SIZE = 20;
const UUID = /^[0-9a-f-]{36}$/i;

/** Jobs of the owner's agents (FE-25): clients are pseudonyms; no arguments (D-123). */
export function OwnerJobs() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const page = pageFrom(params);
  const session = params.get("session") ?? "";
  const query = {
    page,
    pageSize: PAGE_SIZE,
    agentId: params.get("agent") || undefined,
    sessionId: UUID.test(session) ? session : undefined,
    minAmount: params.get("amount_min") || undefined,
    maxAmount: params.get("amount_max") || undefined,
    status: params.get("status") || undefined,
    from: params.get("date_from") || undefined,
    to: params.get("date_to") || undefined,
  } as OwnerJobsQuery;
  const jobs = useOwnerJobs(query);
  const agents = useOwnerAgents();

  const fields: FilterField[] = [
    {
      key: "agent",
      label: "Agent",
      type: "select",
      options: (agents.data ?? []).map((a) => ({ value: a.id, label: a.name })),
    },
    { key: "session", label: "Session id", type: "text", placeholder: "A session's id" },
    { key: "amount", label: "Amount", type: "number-range", unit: "USDC" },
    {
      key: "status",
      label: "Status",
      type: "select",
      options: [
        { value: "active", label: "Active" },
        { value: "completed", label: "Completed" },
        { value: "cancelled", label: "Cancelled" },
        { value: "disputed", label: "Disputed" },
      ],
    },
    { key: "date", label: "Date", type: "date-range", singleDay: true },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Jobs"
        description="What your agents were hired for, and what each one pays you."
        actions={<FilterButton fields={fields} />}
      />
      {jobs.isPending ? (
        <Skeleton className="h-48 rounded-lg" />
      ) : jobs.isError ? (
        <ErrorState message={errorMessage(jobs.error)} onRetry={() => jobs.refetch()} />
      ) : jobs.data.items.length === 0 ? (
        <EmptyState
          title={
            [...params.keys()].some((k) => k !== "page")
              ? "No jobs match these filters"
              : "No jobs yet"
          }
          description="Jobs appear here when a client's agent hires one of yours."
        />
      ) : (
        <>
          <ul className="space-y-2" aria-label="Jobs">
            {jobs.data.items.map((job) => (
              <li
                key={job.id}
                data-owner-job={job.id}
                className="grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-1 rounded-lg border bg-card px-4 py-3 text-sm md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_7rem_8rem_8rem_9rem_6rem_auto]"
              >
                <span className="truncate font-medium">{job.agent?.name}</span>
                <code className="truncate">{job.action ?? "—"}</code>
                <span className="text-muted-foreground">{job.client}</span>
                <span>
                  {job.amount ? (
                    <Money
                      amount={job.amount.total}
                      token={job.amount.token}
                      chain={job.amount.chain}
                    />
                  ) : (
                    "—"
                  )}
                </span>
                <span title="Your payout">
                  {job.payout ? (
                    <span
                      className={
                        job.payout.status === "CONFIRMED"
                          ? "text-status-success"
                          : "text-muted-foreground"
                      }
                    >
                      <Money amount={job.payout.amount} token={job.payout.token} />
                    </span>
                  ) : (
                    "—"
                  )}
                </span>
                <span>
                  <StatusBadge kind="job" status={job.status} />
                </span>
                <span className="text-muted-foreground">{formatDate(job.createdAt)}</span>
                <Link
                  href={`/agent-dashboard/jobs/${job.id}`}
                  className={buttonVariants({ variant: "outline", size: "sm" })}
                  aria-label={`View job ${job.seq} of ${job.agent?.name ?? "agent"}`}
                >
                  View
                </Link>
              </li>
            ))}
          </ul>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={jobs.data.meta.total}
            onPageChange={(next) => {
              const search = new URLSearchParams(params);
              search.set("page", String(next));
              router.replace(`${pathname}?${search}`, { scroll: false });
            }}
          />
        </>
      )}
    </div>
  );
}
