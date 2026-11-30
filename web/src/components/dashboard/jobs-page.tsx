"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import {
  AgentChip,
  CopyButton,
  Elapsed,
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
import { type JobsQuery, useJobsList } from "@/lib/api/queries";
import type { components } from "@/lib/api/schema";
import { cn } from "@/lib/utils";

import { formatDate, formatSeconds, jobTitle, pageFrom, shortId } from "./format";

type JobItem = components["schemas"]["JobListItem"];
const PAGE_SIZE = 20;
const STATUS_OPTIONS = [
  { value: "active", label: "Active" },
  { value: "completed", label: "Completed" },
  { value: "cancelled", label: "Cancelled" },
  { value: "disputed", label: "Disputed" },
];

/** Every job the user's agent hired (FE-07): filters in the URL, page numbers. */
export function JobsPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const page = pageFrom(params);
  const query: JobsQuery = {
    page,
    pageSize: PAGE_SIZE,
    from: params.get("date_from") || undefined,
    to: params.get("date_to") || undefined,
    agentId: params.get("agent") || undefined,
    minAmount: params.get("amount_min") || undefined,
    maxAmount: params.get("amount_max") || undefined,
    status: (params.get("status") as JobsQuery["status"]) || undefined,
  } as JobsQuery;
  const list = useJobsList(query);

  const fields: FilterField[] = [
    { key: "date", label: "Date", type: "date-range", singleDay: true },
    {
      key: "agent",
      label: "Agent",
      type: "search-select",
      placeholder: "Search your agents",
      options: (list.data?.meta.facets.agents ?? []).map((a) => ({ value: a.id, label: a.name })),
    },
    { key: "amount", label: "Amount", type: "number-range", unit: "USDC" },
    { key: "status", label: "Status", type: "select", options: STATUS_OPTIONS },
  ];

  const goTo = (next: number) => {
    const search = new URLSearchParams(params);
    search.set("page", String(next));
    router.replace(`${pathname}?${search}`, { scroll: false });
  };

  const filtered = [...params.keys()].some((k) => k !== "page");

  return (
    <div className="space-y-6">
      <PageHeader
        title="Jobs"
        description="Every job your agent hired, with its status and what it cost."
        actions={<FilterButton fields={fields} />}
      />
      {list.isPending ? (
        <div className="space-y-2">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-16 rounded-lg" />
          ))}
        </div>
      ) : list.isError ? (
        <ErrorState message={errorMessage(list.error)} onRetry={() => list.refetch()} />
      ) : list.data.items.length === 0 ? (
        filtered ? (
          <EmptyState
            title="No jobs match these filters"
            action={
              <Link href={pathname} className={buttonVariants({ variant: "outline" })}>
                Clear filters
              </Link>
            }
          />
        ) : (
          <EmptyState
            title="No jobs yet"
            description="Ask your agent for something and the jobs it hires show up here."
            action={
              <Link href="/user-dashboard/sessions?new=1" className={buttonVariants()}>
                Start a session
              </Link>
            }
          />
        )
      ) : (
        <>
          <ul className="space-y-2" aria-label="Jobs">
            {list.data.items.map((job) => (
              <JobRow key={job.id} job={job} />
            ))}
          </ul>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={list.data.meta.total}
            onPageChange={goTo}
          />
        </>
      )}
    </div>
  );
}

const RUNNING = new Set(["IN_PROGRESS"]);

function JobRow({ job }: { job: JobItem }) {
  const href = `/user-dashboard/jobs/${job.id}`;
  return (
    <li
      data-job={job.id}
      className="grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-2 rounded-lg border bg-card px-4 py-3 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1.6fr)_6rem_6.5rem_8rem_9rem_auto]"
    >
      <div className="min-w-0">
        {job.agent ? (
          <AgentChip
            id={job.agent.id}
            name={job.agent.name}
            avatarUrl={job.agent.avatarUrl}
            tier={job.agent.tier}
          />
        ) : (
          <span className="text-sm text-muted-foreground">Unknown agent</span>
        )}
      </div>
      <Link
        href={href}
        className="col-span-2 min-w-0 truncate font-medium hover:underline md:col-span-1"
      >
        {jobTitle(job)}
      </Link>
      <span className="tabular text-sm text-muted-foreground" title="Time to deliver">
        {RUNNING.has(job.status) && job.paidAt ? (
          <Elapsed since={job.paidAt} className="text-status-info" />
        ) : (
          formatSeconds(job.durationSec)
        )}
      </span>
      <span className="text-sm text-muted-foreground">{formatDate(job.createdAt)}</span>
      <span className="text-sm">
        {job.amount ? (
          <Money amount={job.amount.total} token={job.amount.token} chain={job.amount.chain} />
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </span>
      <span>
        <StatusBadge kind="job" status={job.status} />
      </span>
      <span className="col-span-2 flex items-center justify-between gap-2 md:col-span-1 md:justify-end">
        <span className="inline-flex items-center font-mono text-xs text-muted-foreground">
          {shortId(job.id)}
          <CopyButton value={job.id} label="Copy job id" />
        </span>
        <Link
          href={href}
          className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
          aria-label={`View ${jobTitle(job)}`}
        >
          View
        </Link>
      </span>
    </li>
  );
}
