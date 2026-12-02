"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { ErrorState, Modal, Pagination, Skeleton, formatDecimal } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { recordHref, shortId } from "@/lib/admin/links";
import type { SearchHit } from "@/lib/admin/types";
import type { ApiError } from "@/lib/api/errors";
import { errorMessage } from "@/lib/api/errors";
import { cn } from "@/lib/utils";

/** The console's building blocks: dense, consistent, and in both themes. */

export function AdminPage({
  title,
  description,
  actions,
  children,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h1 className="font-display text-xl font-semibold">{title}</h1>
          {description ? <p className="mt-0.5 text-muted-foreground">{description}</p> : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </header>
      {children}
    </div>
  );
}

export function Panel({
  title,
  actions,
  children,
  className,
}: {
  title?: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={cn("rounded-lg border bg-card", className)}>
      {title || actions ? (
        <header className="flex items-center justify-between gap-2 border-b px-3 py-2">
          {title ? <h2 className="text-sm font-semibold">{title}</h2> : <span />}
          {actions ? <div className="flex items-center gap-1.5">{actions}</div> : null}
        </header>
      ) : null}
      <div className="p-3">{children}</div>
    </section>
  );
}

export type Column<T> = {
  header: string;
  cell: (row: T) => React.ReactNode;
  className?: string;
};

/** A dense table. Rows with an `href` link their first cell. */
export function DataTable<T>({
  columns,
  rows,
  rowKey,
  rowHref,
  empty = "Nothing here.",
  caption,
}: {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  rowHref?: (row: T) => string | null;
  empty?: string;
  caption?: string;
}) {
  if (rows.length === 0) {
    return (
      <p className="rounded-lg border border-dashed px-3 py-6 text-center text-muted-foreground">
        {empty}
      </p>
    );
  }
  return (
    <div className="overflow-x-auto rounded-lg border">
      <table className="w-full text-left">
        {caption ? <caption className="sr-only">{caption}</caption> : null}
        <thead className="bg-muted/50 text-xs text-muted-foreground">
          <tr>
            {columns.map((c) => (
              <th key={c.header} scope="col" className={cn("px-3 py-2 font-medium", c.className)}>
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y">
          {rows.map((row) => {
            const href = rowHref?.(row) ?? null;
            return (
              <tr key={rowKey(row)} className="hover:bg-muted/30">
                {columns.map((c, i) => (
                  <td key={c.header} className={cn("px-3 py-1.5 align-top", c.className)}>
                    {i === 0 && href ? (
                      <Link href={href} className="font-medium text-primary hover:underline">
                        {c.cell(row)}
                      </Link>
                    ) : (
                      c.cell(row)
                    )}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Label / value pairs. */
export function KV({
  items,
  className,
}: {
  items: [string, React.ReactNode][];
  className?: string;
}) {
  return (
    <dl className={cn("grid grid-cols-[minmax(7rem,auto)_1fr] gap-x-4 gap-y-1.5", className)}>
      {items.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="min-w-0 break-words">{value ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function JsonView({ value, className }: { value: unknown; className?: string }) {
  return (
    <pre
      className={cn(
        "max-h-96 overflow-auto rounded-md bg-muted/50 p-2 font-mono text-xs whitespace-pre-wrap",
        className
      )}
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

function show(value: unknown): string {
  if (value === undefined) return "—";
  return typeof value === "string" ? value : JSON.stringify(value);
}

/** Before → after, key by key (an audit entry). */
export function JsonDiff({
  before,
  after,
}: {
  before: Record<string, unknown> | null | undefined;
  after: Record<string, unknown> | null | undefined;
}) {
  const keys = Array.from(new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})]));
  if (keys.length === 0) return <p className="text-muted-foreground">No details.</p>;
  return (
    <table className="w-full font-mono text-xs">
      <thead className="text-muted-foreground">
        <tr>
          <th scope="col" className="py-1 pr-2 text-left font-medium">
            Field
          </th>
          <th scope="col" className="py-1 pr-2 text-left font-medium">
            Before
          </th>
          <th scope="col" className="py-1 text-left font-medium">
            After
          </th>
        </tr>
      </thead>
      <tbody>
        {keys.map((key) => {
          const from = show(before?.[key]);
          const to = show(after?.[key]);
          const changed = from !== to;
          return (
            <tr key={key} className="align-top">
              <td className="py-0.5 pr-2">{key}</td>
              <td
                className={cn(
                  "py-0.5 pr-2 break-all",
                  changed && "text-status-danger line-through"
                )}
              >
                {from}
              </td>
              <td className={cn("py-0.5 break-all", changed && "text-status-success")}>{to}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** A confirmation that needs a written reason (every admin write that takes one). */
export function ReasonDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = "Confirm",
  destructive = false,
  label = "Reason",
  minLength = 3,
  onConfirm,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  confirmLabel?: string;
  destructive?: boolean;
  label?: string;
  minLength?: number;
  onConfirm: (reason: string) => Promise<unknown>;
  children?: React.ReactNode;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const id = `reason-${title.replace(/\W+/g, "-").toLowerCase()}`;
  const close = (next: boolean) => {
    if (busy) return;
    onOpenChange(next);
    if (!next) {
      setReason("");
      setError(null);
    }
  };
  return (
    <Modal
      open={open}
      onOpenChange={close}
      title={title}
      description={description}
      footer={
        <>
          <Button variant="outline" disabled={busy} onClick={() => close(false)}>
            Cancel
          </Button>
          <Button
            variant={destructive ? "destructive" : "default"}
            disabled={busy || reason.trim().length < minLength}
            onClick={async () => {
              setBusy(true);
              setError(null);
              try {
                await onConfirm(reason.trim());
                setReason("");
                onOpenChange(false);
              } catch (err) {
                setError(errorMessage(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        {children}
        <div className="space-y-1">
          <Label htmlFor={id}>{label}</Label>
          <Textarea id={id} value={reason} onChange={(e) => setReason(e.target.value)} rows={3} />
        </div>
        {error ? (
          <p role="alert" className="text-status-danger">
            {error}
          </p>
        ) : null}
      </div>
    </Modal>
  );
}

export function Textarea(props: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      {...props}
      className={cn(
        "w-full rounded-md border border-input bg-transparent px-2.5 py-1.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
        props.className
      )}
    />
  );
}

export function Select({
  label,
  value,
  onChange,
  options,
  id,
  className,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
  id?: string;
  className?: string;
}) {
  const selectId = id ?? `select-${label.replace(/\W+/g, "-").toLowerCase()}`;
  return (
    <div className={cn("space-y-1", className)}>
      <Label htmlFor={selectId}>{label}</Label>
      <select
        id={selectId}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-8 w-full rounded-md border border-input bg-background px-2 text-sm"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  );
}

export function RecordLink({
  kind,
  id,
  children,
}: {
  kind: SearchHit["kind"];
  id: string | null | undefined;
  children?: React.ReactNode;
}) {
  if (!id) return <span className="text-muted-foreground">—</span>;
  return (
    <Link href={recordHref(kind, id)} className="font-mono text-primary hover:underline">
      {children ?? shortId(id)}
    </Link>
  );
}

/** Tabs kept in the URL (`?tab=`), so a tab can be linked to. */
export function UrlTabs({ tabs }: { tabs: { id: string; label: string }[] }) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const current = params.get("tab") ?? tabs[0]?.id;
  return (
    <div role="tablist" aria-label="Sections" className="flex flex-wrap gap-1 border-b">
      {tabs.map((tab) => (
        <button
          key={tab.id}
          role="tab"
          type="button"
          aria-selected={tab.id === current}
          onClick={() => {
            const search = new URLSearchParams(params);
            search.set("tab", tab.id);
            search.delete("page");
            router.replace(`${pathname}?${search}`, { scroll: false });
          }}
          className={cn(
            "-mb-px border-b-2 border-transparent px-3 py-1.5 font-medium text-muted-foreground hover:text-foreground",
            tab.id === current && "border-primary text-primary"
          )}
        >
          {tab.label}
        </button>
      ))}
    </div>
  );
}

export function useTab(defaultTab: string): string {
  return useSearchParams().get("tab") ?? defaultTab;
}

/** Loading and error states around a query; renders `children(data)` once it's there. */
export function Loaded<T>({
  query,
  children,
  skeleton = "h-40",
}: {
  query: {
    data?: T;
    isPending: boolean;
    isError: boolean;
    error: ApiError | null;
    refetch: () => unknown;
  };
  children: (data: T) => React.ReactNode;
  skeleton?: string;
}) {
  if (query.isPending) return <Skeleton className={cn("w-full", skeleton)} />;
  if (query.isError || query.data === undefined) {
    return <ErrorState message={errorMessage(query.error)} onRetry={() => query.refetch()} />;
  }
  return <>{children(query.data)}</>;
}

/** Offset paging from `?page=` for lists that return `{items, meta}`. */
export function usePaging(limit = 50) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const page = Math.max(1, Number(params.get("page") ?? 1) || 1);
  return {
    page,
    limit,
    offset: (page - 1) * limit,
    pager: (total: number) => (
      <Pagination
        page={page}
        pageSize={limit}
        total={total}
        onPageChange={(next) => {
          const search = new URLSearchParams(params);
          search.set("page", String(next));
          router.replace(`${pathname}?${search}`, { scroll: false });
        }}
      />
    ),
  };
}

/** Previous / next for lists without a total (`hasNext`: the page came back full). */
export function useSimplePaging(limit = 50) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const page = Math.max(1, Number(params.get("page") ?? 1) || 1);
  const go = (next: number) => {
    const search = new URLSearchParams(params);
    search.set("page", String(next));
    router.replace(`${pathname}?${search}`, { scroll: false });
  };
  return {
    limit,
    offset: (page - 1) * limit,
    pager: (count: number) =>
      page > 1 || count >= limit ? (
        <nav aria-label="Pagination" className="flex items-center justify-end gap-2">
          <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => go(page - 1)}>
            Previous
          </Button>
          <span className="tabular text-muted-foreground">Page {page}</span>
          <Button variant="outline" size="sm" disabled={count < limit} onClick={() => go(page + 1)}>
            Next
          </Button>
        </nav>
      ) : null,
  };
}

/** A URL query param as state (filters). */
export function useParam(name: string): [string, (value: string) => void] {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  return [
    params.get(name) ?? "",
    (value) => {
      const search = new URLSearchParams(params);
      if (value) search.set(name, value);
      else search.delete(name);
      search.delete("page");
      router.replace(`${pathname}?${search}`, { scroll: false });
    },
  ];
}

const DECIMALS: Record<string, number> = { USDC: 6, XLM: 7, SOL: 9, ETH: 18 };

/** Base units as a decimal string, when the token's decimals are known. */
export function fromBase(base: string | number | null | undefined, token: string): string {
  if (base === null || base === undefined) return "—";
  const decimals = DECIMALS[token];
  const raw = String(base);
  if (decimals === undefined || !/^-?\d+$/.test(raw)) return raw;
  const negative = raw.startsWith("-");
  const digits = (negative ? raw.slice(1) : raw).padStart(decimals + 1, "0");
  const whole = digits.slice(0, -decimals);
  const fraction = digits.slice(-decimals).replace(/0+$/, "");
  return `${negative ? "-" : ""}${formatDecimal(whole)}${fraction ? `.${fraction}` : ""}`;
}

export function BaseAmount({
  base,
  token,
}: {
  base: string | number | null | undefined;
  token: string;
}) {
  return (
    <span className="tabular whitespace-nowrap">
      {fromBase(base, token)} <span className="text-muted-foreground">{token}</span>
    </span>
  );
}

/** A count that links to its queue (D-109); highlighted when there's something to do. */
export function QueueCounter({
  label,
  count,
  href,
  hint,
  tone = "warning",
}: {
  label: string;
  count: number;
  href: string;
  hint?: string;
  tone?: "warning" | "danger" | "info";
}) {
  const busy = count > 0;
  return (
    <Link
      href={href}
      className={cn(
        "flex flex-col gap-0.5 rounded-lg border bg-card px-3 py-2.5 hover:border-primary/60",
        busy && tone === "danger" && "border-status-danger/50",
        busy && tone === "warning" && "border-status-warning/50"
      )}
    >
      <span className="text-muted-foreground">{label}</span>
      <span
        className={cn(
          "tabular text-2xl font-semibold",
          busy && tone === "danger" && "text-status-danger",
          busy && tone === "warning" && "text-status-warning",
          busy && tone === "info" && "text-status-info"
        )}
      >
        {count}
      </span>
      {hint ? <span className="text-xs text-muted-foreground">{hint}</span> : null}
    </Link>
  );
}

export function Muted({ children }: { children: React.ReactNode }) {
  return <span className="text-muted-foreground">{children}</span>;
}

export function DateTime({ value }: { value: string | null | undefined }) {
  if (!value) return <Muted>—</Muted>;
  const date = new Date(value);
  return (
    <time dateTime={value} title={date.toISOString()} className="tabular whitespace-nowrap">
      {date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
    </time>
  );
}
