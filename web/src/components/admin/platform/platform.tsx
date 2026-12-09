"use client";

import Link from "next/link";
import { useState } from "react";

import { StatusBadge, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { auditTargetHref } from "@/lib/admin/links";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { Json, Page } from "@/lib/admin/types";
import type { components } from "@/lib/api/schema";

import {
  AdminPage,
  DataTable,
  DateTime,
  JsonDiff,
  JsonView,
  Loaded,
  Panel,
  ReasonDialog,
  Select,
  Textarea,
  useParam,
  usePaging,
  useSimplePaging,
} from "../kit";
import { str } from "../records";

import { MarketDataPanel } from "./market-data";

type Setting = components["schemas"]["SettingRead"];
type SettingHistory = components["schemas"]["SettingHistoryRead"];
type AuditEntry = components["schemas"]["AuditEntryRead"];

// ── Settings ──────────────────────────────────────────────────────────────────

/** Every DB-backed setting by scope: value, default, a checked edit and history. */
export function SettingsPage() {
  const settings = useAdminQuery<Setting[]>("/admin/settings");
  const [open, setOpen] = useState<string | null>(null);
  return (
    <AdminPage
      title="Settings"
      description="Platform settings stored in the database. Every change is kept with its reason."
    >
      <Loaded query={settings}>
        {(rows) =>
          (["money", "operations"] as const).map((scope) => (
            <Panel key={scope} title={scope === "money" ? "Money (finance)" : "Operations"}>
              <ul className="divide-y">
                {rows
                  .filter((s) => s.scope === scope)
                  .map((s) => (
                    <li key={s.key} className="py-2">
                      <button
                        type="button"
                        aria-expanded={open === s.key}
                        onClick={() => setOpen(open === s.key ? null : s.key)}
                        className="flex w-full flex-wrap items-baseline gap-2 text-left"
                      >
                        <code className="font-medium">{s.key}</code>
                        <span className="min-w-0 flex-1 truncate font-mono text-xs text-muted-foreground">
                          {JSON.stringify(s.value)}
                        </span>
                        {s.isDefault ? null : (
                          <span className="text-xs text-status-info">changed</span>
                        )}
                      </button>
                      <p className="text-muted-foreground">{s.description}</p>
                      {open === s.key ? <SettingEditor setting={s} /> : null}
                    </li>
                  ))}
              </ul>
            </Panel>
          ))
        }
      </Loaded>
    </AdminPage>
  );
}

function SettingEditor({ setting }: { setting: Setting }) {
  const history = useAdminQuery<SettingHistory[]>(`/admin/settings/${setting.key}/history`);
  const save = useAdminMutation<{ value: unknown; reason: string }>(
    "PUT",
    `/admin/settings/${setting.key}`
  );
  const [text, setText] = useState(JSON.stringify(setting.value, null, 2));
  const [confirm, setConfirm] = useState(false);
  let parsed: unknown;
  let invalid = false;
  try {
    parsed = JSON.parse(text);
  } catch {
    invalid = true;
  }
  return (
    <div className="mt-2 grid gap-3 md:grid-cols-2">
      <div className="space-y-1.5">
        <Label htmlFor={`setting-${setting.key}`}>Value (JSON)</Label>
        <Textarea
          id={`setting-${setting.key}`}
          rows={Math.min(10, text.split("\n").length + 1)}
          className="font-mono text-xs"
          value={text}
          readOnly={!setting.canEdit}
          onChange={(e) => setText(e.target.value)}
        />
        <p className="text-xs text-muted-foreground">
          Default: <code>{JSON.stringify(setting.default)}</code>
        </p>
        {setting.canEdit ? (
          <Button size="sm" disabled={invalid} onClick={() => setConfirm(true)}>
            Save…
          </Button>
        ) : (
          <p className="text-xs text-muted-foreground">
            Your role can read this setting but not change it.
          </p>
        )}
        {invalid ? <p className="text-xs text-status-danger">Not valid JSON.</p> : null}
      </div>
      <div>
        <h3 className="mb-1 font-semibold">History</h3>
        <Loaded query={history} skeleton="h-16">
          {(rows) =>
            rows.length === 0 ? (
              <p className="text-muted-foreground">Never changed.</p>
            ) : (
              <ul className="space-y-1">
                {rows.map((h, i) => (
                  <li key={i} className="rounded bg-muted/40 p-1.5 text-xs">
                    <span className="text-muted-foreground">{timeAgo(h.changedAt)}:</span>{" "}
                    <code>{JSON.stringify(h.oldValue)}</code> →{" "}
                    <code>{JSON.stringify(h.newValue)}</code>
                    {h.reason ? (
                      <span className="block text-muted-foreground">{h.reason}</span>
                    ) : null}
                  </li>
                ))}
              </ul>
            )
          }
        </Loaded>
      </div>
      <ReasonDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Change ${setting.key}?`}
        description="It applies right away."
        confirmLabel="Save"
        onConfirm={async (reason) => {
          await save.mutateAsync({ value: parsed, reason });
          toast.success("Saved");
        }}
      />
    </div>
  );
}

// ── Indexers, outbox, tasks ───────────────────────────────────────────────────

export function IndexersPage() {
  const indexers = useAdminQuery<Json[]>("/admin/indexers");
  return (
    <AdminPage
      title="Indexers"
      description="The chain watchers that see deposits: heartbeats and cursors."
    >
      <Loaded query={indexers}>
        {(rows) => (
          <DataTable
            caption="Indexers"
            rows={rows}
            rowKey={(r) => str(r, "name")}
            columns={[
              { header: "Indexer", cell: (r) => str(r, "name") },
              { header: "Chain", cell: (r) => str(r, "chain") },
              {
                header: "Heartbeat",
                cell: (r) => (str(r, "lastHeartbeat") ? timeAgo(str(r, "lastHeartbeat")) : "never"),
              },
              {
                header: "State",
                cell: (r) =>
                  r.stale ? (
                    <span className="text-status-danger">
                      Stale (over {str(r, "thresholdSeconds")} s)
                    </span>
                  ) : (
                    <span className="text-status-success">OK</span>
                  ),
              },
              {
                header: "Cursor",
                cell: (r) => <code className="break-all">{str(r, "cursor") || "—"}</code>,
              },
              {
                header: "Cursor moved",
                cell: (r) => <DateTime value={str(r, "cursorUpdatedAt") || null} />,
              },
            ]}
          />
        )}
      </Loaded>
      <MarketDataPanel />
    </AdminPage>
  );
}

export function OutboxPage() {
  const role = useAdminSession((s) => s.admin?.role);
  const [state, setState] = useParam("state");
  const { limit, offset, pager } = usePaging(50);
  const events = useAdminQuery<Page<Json>>("/admin/outbox", {
    state: state || "failed",
    limit,
    offset,
  });
  const retry = useAdminMutation<string>(
    "POST",
    (id) => `/admin/outbox/${id}/retry`,
    () => undefined
  );
  return (
    <AdminPage
      title="Outbox"
      description="Events the platform delivers after a change (notifications, matching, settlement)."
      actions={
        <Select
          label="Show"
          value={state || "failed"}
          onChange={setState}
          options={[
            { value: "failed", label: "Failed" },
            { value: "pending", label: "Waiting" },
          ]}
        />
      }
    >
      <Loaded query={events}>
        {(d) => (
          <>
            <DataTable
              caption="Outbox events"
              rows={d.items}
              rowKey={(e) => str(e, "id")}
              empty={state === "pending" ? "Nothing waiting." : "No failed events."}
              columns={[
                { header: "Event", cell: (e) => <code>{str(e, "eventType")}</code> },
                {
                  header: "For",
                  cell: (e) => `${str(e, "aggregateType")} ${str(e, "aggregateId").slice(0, 8)}`,
                },
                { header: "Attempts", cell: (e) => str(e, "attempts"), className: "tabular" },
                {
                  header: "Error",
                  cell: (e) => (
                    <span className="line-clamp-2 text-status-danger">
                      {str(e, "lastError") || "—"}
                    </span>
                  ),
                },
                {
                  header: "When",
                  cell: (e) => <DateTime value={str(e, "failedAt") || str(e, "availableAt")} />,
                },
                {
                  header: "",
                  cell: (e) =>
                    e.failedAt && can(role, "outbox.retry") ? (
                      <Button
                        size="sm"
                        onClick={async () => {
                          await retry.mutateAsync(str(e, "id"));
                          toast.success("Queued again");
                        }}
                      >
                        Retry
                      </Button>
                    ) : null,
                },
              ]}
            />
            {pager(d.meta.total)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

export function TasksPage() {
  const [status, setStatus] = useParam("status");
  const [task, setTask] = useParam("task");
  const [name, setName] = useParam("name");
  const [trigger, setTrigger] = useParam("trigger");
  const { limit, offset, pager } = usePaging(50);
  const runs = useAdminQuery<Page<Json> & { meta: { flowerUrl?: string; tasks?: string[] } }>(
    "/admin/task-runs",
    {
      status: status || undefined,
      task: task || undefined,
      name: name || undefined,
      trigger: trigger || undefined,
      limit,
      offset,
    }
  );
  const taskNames = runs.data?.meta.tasks ?? (name ? [name] : []);
  const [open, setOpen] = useState<string | null>(null);
  return (
    <AdminPage
      title="Tasks"
      description="Background task runs, newest first."
      actions={
        runs.data?.meta.flowerUrl ? (
          <a
            href={runs.data.meta.flowerUrl}
            target="_blank"
            rel="noreferrer"
            className="text-primary hover:underline"
          >
            Open Flower
          </a>
        ) : null
      }
    >
      <div className="flex flex-wrap items-end gap-2">
        <Select
          label="Task"
          value={name}
          onChange={setName}
          options={[
            { value: "", label: "Every task" },
            ...taskNames.map((t) => ({ value: t, label: t })),
          ]}
        />
        <div className="space-y-1">
          <Label htmlFor="task-name">Name contains</Label>
          <Input
            id="task-name"
            defaultValue={task}
            placeholder="e.g. payments"
            className="h-8 w-48"
            onKeyDown={(e) => e.key === "Enter" && setTask(e.currentTarget.value.trim())}
          />
        </div>
        <Select
          label="Trigger"
          value={trigger}
          onChange={setTrigger}
          options={["", "BEAT", "MANUAL", "EVENT"].map((v) => ({
            value: v,
            label: v ? v.charAt(0) + v.slice(1).toLowerCase() : "Any",
          }))}
        />
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={["", "RUNNING", "SUCCESS", "FAILED"].map((v) => ({
            value: v,
            label: v || "Any",
          }))}
        />
      </div>
      <Loaded query={runs}>
        {(d) => (
          <>
            <DataTable
              caption="Task runs"
              rows={d.items}
              rowKey={(r) => str(r, "id")}
              empty="No task runs match."
              columns={[
                {
                  header: "Task",
                  cell: (r) => (
                    <button
                      type="button"
                      className="font-mono text-primary hover:underline"
                      onClick={() => setOpen(open === str(r, "id") ? null : str(r, "id"))}
                    >
                      {str(r, "task")}
                    </button>
                  ),
                },
                {
                  header: "Status",
                  cell: (r) => <StatusBadge kind="task" status={str(r, "status")} />,
                },
                { header: "Trigger", cell: (r) => str(r, "trigger") },
                { header: "Started", cell: (r) => <DateTime value={str(r, "startedAt")} /> },
                {
                  header: "Took",
                  cell: (r) => (str(r, "durationMs") ? `${str(r, "durationMs")} ms` : "—"),
                  className: "tabular",
                },
                {
                  header: "Error",
                  cell: (r) => (
                    <span className="line-clamp-1 text-status-danger">{str(r, "error")}</span>
                  ),
                },
              ]}
            />
            {open ? <JsonView value={d.items.find((r) => str(r, "id") === open)} /> : null}
            {pager(d.meta.total)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

// ── Audit log ─────────────────────────────────────────────────────────────────

export function AuditPage() {
  const role = useAdminSession((s) => s.admin?.role);
  const [action, setAction] = useParam("action");
  const [targetType, setTargetType] = useParam("targetType");
  const [targetId] = useParam("targetId");
  const [q, setQ] = useParam("q");
  const [adminId, setAdminId] = useParam("adminId");
  const [start, setStart] = useParam("from");
  const { limit, offset, pager } = useSimplePaging(50);
  const admins = useAdminQuery<Json[]>(role === "SUPERADMIN" ? "/admin/admins" : null);
  const entries = useAdminQuery<AuditEntry[]>("/admin/audit-log", {
    action,
    targetType,
    targetId,
    q,
    adminId,
    from: start ? new Date(start).toISOString() : undefined,
    limit,
    offset,
  });
  const [open, setOpen] = useState<string | null>(null);
  const who = (id: string | null) =>
    id ? String((admins.data ?? []).find((a) => a.id === id)?.email ?? id.slice(0, 8)) : "CLI";
  return (
    <AdminPage
      title="Audit log"
      description={
        role === "SUPERADMIN"
          ? "Every admin action, with before and after."
          : "Your own admin actions, with before and after."
      }
    >
      <div className="flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <Label htmlFor="audit-q">Search</Label>
          <Input
            id="audit-q"
            defaultValue={q}
            placeholder="Action, target id or IP"
            className="h-8 w-56"
            onKeyDown={(e) => e.key === "Enter" && setQ(e.currentTarget.value.trim())}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="audit-action">Action starts with</Label>
          <Input
            id="audit-action"
            defaultValue={action}
            placeholder="agent."
            className="h-8 w-40"
            onKeyDown={(e) => e.key === "Enter" && setAction(e.currentTarget.value.trim())}
          />
        </div>
        <Select
          label="Target"
          value={targetType}
          onChange={setTargetType}
          options={[
            "",
            "user",
            "agent",
            "session",
            "dispute",
            "deposit",
            "transfer",
            "approval",
            "invoice",
            "setting",
            "network_fee",
            "admin",
            "outbox_event",
          ].map((v) => ({ value: v, label: v || "Any" }))}
        />
        {role === "SUPERADMIN" ? (
          <Select
            label="Admin"
            value={adminId}
            onChange={setAdminId}
            options={[
              { value: "", label: "Anyone" },
              ...(admins.data ?? []).map((a) => ({ value: String(a.id), label: String(a.email) })),
            ]}
          />
        ) : null}
        <div className="space-y-1">
          <Label htmlFor="audit-from">Since</Label>
          <Input
            id="audit-from"
            type="date"
            value={start}
            onChange={(e) => setStart(e.target.value)}
            className="h-8"
          />
        </div>
      </div>
      <Loaded query={entries}>
        {(rows) => (
          <>
            <div className="overflow-x-auto rounded-lg border">
              <table className="w-full text-left">
                <caption className="sr-only">Audit log</caption>
                <thead className="bg-muted/50 text-xs text-muted-foreground">
                  <tr>
                    {["When", "Admin", "Action", "Target", "IP", ""].map((h) => (
                      <th key={h} scope="col" className="px-3 py-2 font-medium">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {rows.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-3 py-6 text-center text-muted-foreground">
                        No entries match.
                      </td>
                    </tr>
                  ) : null}
                  {rows.map((r) => {
                    const href = auditTargetHref(r.targetType, r.targetId ?? null);
                    return (
                      <AuditRow
                        key={r.id}
                        entry={r}
                        open={open === r.id}
                        onToggle={() => setOpen(open === r.id ? null : r.id)}
                        who={who(r.adminId ?? null)}
                        href={href}
                      />
                    );
                  })}
                </tbody>
              </table>
            </div>
            {pager(rows.length)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

function AuditRow({
  entry,
  open,
  onToggle,
  who,
  href,
}: {
  entry: AuditEntry;
  open: boolean;
  onToggle: () => void;
  who: string;
  href: string | null;
}) {
  const target = `${entry.targetType} ${entry.targetId?.slice(0, 12) ?? ""}`;
  return (
    <>
      <tr className="hover:bg-muted/30">
        <td className="px-3 py-1.5">
          <DateTime value={entry.createdAt} />
        </td>
        <td className="px-3 py-1.5">
          {who}{" "}
          {entry.via === "cli" ? (
            <span className="text-xs text-muted-foreground">(CLI)</span>
          ) : null}
        </td>
        <td className="px-3 py-1.5">
          <code>{entry.action}</code>
        </td>
        <td className="px-3 py-1.5">
          {href ? (
            <Link href={href} className="text-primary hover:underline">
              {target}
            </Link>
          ) : (
            target
          )}
        </td>
        <td className="px-3 py-1.5 text-muted-foreground">{entry.ip ?? "—"}</td>
        <td className="px-3 py-1.5">
          <button
            type="button"
            aria-expanded={open}
            className="text-primary hover:underline"
            onClick={onToggle}
          >
            {open ? "Hide" : "Changes"}
          </button>
        </td>
      </tr>
      {open ? (
        <tr>
          <td colSpan={6} className="bg-muted/20 px-3 py-2">
            <JsonDiff
              before={entry.before as Record<string, unknown> | null}
              after={entry.after as Record<string, unknown> | null}
            />
          </td>
        </tr>
      ) : null}
    </>
  );
}
