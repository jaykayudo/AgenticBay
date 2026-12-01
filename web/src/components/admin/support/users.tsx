"use client";

import { useState } from "react";

import { Money, StatusBadge, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { Json, Page } from "@/lib/admin/types";
import type { components } from "@/lib/api/schema";

import {
  AdminPage,
  BaseAmount,
  DataTable,
  DateTime,
  KV,
  Loaded,
  Panel,
  ReasonDialog,
  Select,
  UrlTabs,
  useParam,
  usePaging,
  useSimplePaging,
  useTab,
} from "../kit";
import { InvoicesTable, JobsTable, SessionsTable } from "../records";

type UserRow = components["schemas"]["UserRead"];
type UserDetail = UserRow & {
  firstName: string | null;
  lastName: string | null;
  limits: Record<string, string | boolean | null>;
  signIn: {
    providers: string[];
    activeSessions: number;
    locked: boolean;
    retryAfter: number | null;
    recentFailures: number;
  };
  counts: Record<string, number>;
};

/** Users: search by email, name or id; filter by status. */
export function UsersList() {
  const [q, setQ] = useParam("q");
  const [status, setStatus] = useParam("status");
  const { limit, offset, pager } = useSimplePaging(50);
  const users = useAdminQuery<UserRow[]>("/admin/users", { q, status, limit, offset });
  return (
    <AdminPage title="Users" description="Everyone with an account.">
      <div className="flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <Label htmlFor="user-q">Search</Label>
          <Input
            id="user-q"
            defaultValue={q}
            placeholder="Email, name or id"
            className="h-8 w-64"
            onKeyDown={(e) => e.key === "Enter" && setQ(e.currentTarget.value.trim())}
          />
        </div>
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={["", "ACTIVE", "SUSPENDED", "BANNED", "PENDING"].map((v) => ({
            value: v,
            label: v || "Any",
          }))}
        />
      </div>
      <Loaded query={users}>
        {(rows) => (
          <>
            <DataTable
              caption="Users"
              rows={rows}
              rowKey={(u) => u.id}
              rowHref={(u) => `/admin/users/${u.id}`}
              empty="No users match."
              columns={[
                { header: "Email", cell: (u) => u.email },
                { header: "Name", cell: (u) => u.displayName ?? "—" },
                { header: "Status", cell: (u) => <StatusBadge kind="user" status={u.status} /> },
                { header: "Verified", cell: (u) => (u.emailVerified ? "Yes" : "No") },
                { header: "Joined", cell: (u) => timeAgo(u.createdAt) },
              ]}
            />
            {pager(rows.length)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

const TABS = [
  { id: "profile", label: "Profile" },
  { id: "wallets", label: "Wallets" },
  { id: "sessions", label: "Sessions" },
  { id: "jobs", label: "Jobs" },
  { id: "invoices", label: "Invoices" },
  { id: "transactions", label: "Ledger" },
  { id: "api-keys", label: "API keys" },
  { id: "notifications", label: "Notifications" },
];

/** One user, with everything support needs, and the account actions. */
export function UserDetailPage({ userId }: { userId: string }) {
  const role = useAdminSession((s) => s.admin?.role);
  const user = useAdminQuery<UserDetail>(`/admin/users/${userId}`);
  const tab = useTab("profile");
  const setStatus = useAdminMutation<string>(
    "PATCH",
    `/admin/users/${userId}/status`,
    (status) => ({ status })
  );
  const unlock = useAdminMutation<string>("POST", `/admin/users/${userId}/unlock`, (reason) => ({
    reason,
  }));
  const reset = useAdminMutation<string>(
    "POST",
    `/admin/users/${userId}/reset-sign-in`,
    (reason) => ({ reason })
  );
  const message = useAdminMutation<{ title: string; body: string }>(
    "POST",
    `/admin/users/${userId}/message`
  );
  const [dialog, setDialog] = useState<
    "SUSPENDED" | "BANNED" | "ACTIVE" | "unlock" | "reset" | "message" | null
  >(null);
  const [title, setTitle] = useState("");

  return (
    <Loaded query={user} skeleton="h-96">
      {(u) => (
        <AdminPage
          title={
            <span className="flex items-center gap-2">
              {u.email} <StatusBadge kind="user" status={u.status} />
            </span>
          }
          description={[u.displayName, `joined ${timeAgo(u.createdAt)}`]
            .filter(Boolean)
            .join(" · ")}
          actions={
            <>
              {can(role, "user.message") ? (
                <Button variant="outline" onClick={() => setDialog("message")}>
                  Send a message
                </Button>
              ) : null}
              {can(role, "user.status") && u.status === "ACTIVE" ? (
                <>
                  <Button variant="outline" onClick={() => setDialog("SUSPENDED")}>
                    Suspend
                  </Button>
                  <Button variant="outline" onClick={() => setDialog("BANNED")}>
                    Ban
                  </Button>
                </>
              ) : null}
              {can(role, "user.status") && (u.status === "SUSPENDED" || u.status === "BANNED") ? (
                <Button variant="outline" onClick={() => setDialog("ACTIVE")}>
                  Reactivate
                </Button>
              ) : null}
            </>
          }
        >
          <UrlTabs tabs={TABS} />
          {tab === "profile" ? (
            <div className="grid gap-3 lg:grid-cols-3">
              <Panel title="Profile">
                <KV
                  items={[
                    ["Name", [u.firstName, u.lastName].filter(Boolean).join(" ") || "—"],
                    ["Display name", u.displayName ?? "—"],
                    ["Username", u.username ?? "—"],
                    ["Role", u.role],
                    ["Email verified", u.emailVerified ? "Yes" : "No"],
                    ["Id", <code key="i">{u.id}</code>],
                  ]}
                />
              </Panel>
              <Panel
                title="Sign-in"
                actions={
                  can(role, "user.signin") ? (
                    <>
                      {u.signIn.locked ? (
                        <Button size="sm" variant="outline" onClick={() => setDialog("unlock")}>
                          Unlock
                        </Button>
                      ) : null}
                      <Button size="sm" variant="outline" onClick={() => setDialog("reset")}>
                        Reset sign-in
                      </Button>
                    </>
                  ) : null
                }
              >
                <KV
                  items={[
                    ["Methods", u.signIn.providers.join(", ") || "—"],
                    ["Active sessions", u.signIn.activeSessions],
                    [
                      "Locked",
                      u.signIn.locked ? (
                        <span key="l" className="text-status-danger">
                          Yes, for {Math.ceil((u.signIn.retryAfter ?? 0) / 60)} more min
                        </span>
                      ) : (
                        "No"
                      ),
                    ],
                    ["Recent failed sign-ins", u.signIn.recentFailures],
                  ]}
                />
              </Panel>
              <Panel title="Limits and counts">
                <KV
                  items={[
                    ["Per job", String(u.limits.perJob ?? "—")],
                    ["Per day", String(u.limits.daily ?? "—")],
                    ["Confirm above", String(u.limits.confirmAbove ?? "—")],
                    ["Auto-pay", u.limits.autoPay ? "On" : "Off"],
                    ...Object.entries(u.counts).map(
                      ([k, v]) => [k[0].toUpperCase() + k.slice(1), v] as [string, number]
                    ),
                  ]}
                />
              </Panel>
            </div>
          ) : null}
          {tab === "wallets" ? <UserWallets userId={userId} /> : null}
          {["sessions", "jobs", "invoices", "transactions", "notifications"].includes(tab) ? (
            <UserList userId={userId} part={tab} />
          ) : null}
          {tab === "api-keys" ? <UserKeys userId={userId} /> : null}

          <ReasonDialog
            open={dialog === "SUSPENDED" || dialog === "BANNED" || dialog === "ACTIVE"}
            onOpenChange={(next) => !next && setDialog(null)}
            title={
              dialog === "ACTIVE"
                ? "Reactivate this user?"
                : dialog === "BANNED"
                  ? "Ban this user?"
                  : "Suspend this user?"
            }
            description={
              dialog === "ACTIVE"
                ? "They can sign in and hire agents again."
                : "They can't sign in or start jobs while this lasts."
            }
            confirmLabel={
              dialog === "ACTIVE" ? "Reactivate" : dialog === "BANNED" ? "Ban" : "Suspend"
            }
            destructive={dialog !== "ACTIVE"}
            label="Reason (for the audit log)"
            onConfirm={async () => {
              await setStatus.mutateAsync(dialog as string);
              toast.success("Status changed");
            }}
          />
          <ReasonDialog
            open={dialog === "unlock" || dialog === "reset"}
            onOpenChange={(next) => !next && setDialog(null)}
            title={dialog === "unlock" ? "Unlock sign-in?" : "Reset sign-in?"}
            description={
              dialog === "unlock"
                ? "Clears the lock after too many failed sign-ins."
                : "Signs them out on every device and clears any lock."
            }
            confirmLabel={dialog === "unlock" ? "Unlock" : "Reset"}
            onConfirm={async (reason) => {
              await (dialog === "unlock" ? unlock : reset).mutateAsync(reason);
              toast.success(dialog === "unlock" ? "Unlocked" : "Signed out everywhere");
            }}
          />
          <ReasonDialog
            open={dialog === "message"}
            onOpenChange={(next) => !next && setDialog(null)}
            title="Send a message"
            description="They see it in their notifications (and by email, by their preferences)."
            label="Message"
            confirmLabel="Send"
            onConfirm={async (body) => {
              await message.mutateAsync({
                title: title.trim() || "A message from Agentic Bay",
                body,
              });
              setTitle("");
              toast.success("Sent");
            }}
          >
            <div className="space-y-1">
              <Label htmlFor="message-title">Title</Label>
              <Input id="message-title" value={title} onChange={(e) => setTitle(e.target.value)} />
            </div>
          </ReasonDialog>
        </AdminPage>
      )}
    </Loaded>
  );
}

type Wallet = {
  id: string;
  chain: string;
  address: string;
  activationStatus: string;
  balances: Record<string, string>;
  spendable: string;
};

function UserWallets({ userId }: { userId: string }) {
  const wallets = useAdminQuery<{ platform: Wallet[]; connected: Json[] }>(
    `/admin/users/${userId}/wallets`
  );
  return (
    <Loaded query={wallets}>
      {(w) => (
        <div className="space-y-3">
          <Panel title="Platform wallets">
            <DataTable
              caption="Platform wallets"
              rows={w.platform}
              rowKey={(r) => r.id}
              empty="No platform wallet."
              columns={[
                { header: "Chain", cell: (r) => r.chain },
                { header: "Address", cell: (r) => <code className="break-all">{r.address}</code> },
                {
                  header: "State",
                  cell: (r) => <StatusBadge kind="activation" status={r.activationStatus} />,
                },
                { header: "Spendable", cell: (r) => <Money amount={r.spendable} token="USDC" /> },
                {
                  header: "Balances",
                  cell: (r) =>
                    Object.entries(r.balances)
                      .map(([t, v]) => `${v} ${t}`)
                      .join(" · "),
                },
              ]}
            />
          </Panel>
          <Panel title="Connected wallets">
            <DataTable
              caption="Connected wallets"
              rows={w.connected}
              rowKey={(r) => String(r.id)}
              empty="No connected wallet."
              columns={[
                { header: "Chain", cell: (r) => String(r.chain) },
                {
                  header: "Address",
                  cell: (r) => <code className="break-all">{String(r.address)}</code>,
                },
                { header: "Verified", cell: (r) => <DateTime value={r.verifiedAt as string} /> },
              ]}
            />
          </Panel>
        </div>
      )}
    </Loaded>
  );
}

function UserList({ userId, part }: { userId: string; part: string }) {
  const { limit, offset, pager } = usePaging(25);
  const data = useAdminQuery<Page<Json>>(`/admin/users/${userId}/${part}`, { limit, offset });
  return (
    <Loaded query={data}>
      {(d) => (
        <div className="space-y-2">
          {part === "sessions" ? <SessionsTable rows={d.items} /> : null}
          {part === "jobs" ? <JobsTable rows={d.items} /> : null}
          {part === "invoices" ? <InvoicesTable rows={d.items} /> : null}
          {part === "transactions" ? (
            <DataTable
              caption="Ledger entries"
              rows={d.items}
              rowKey={(r) => String(r.id)}
              empty="No ledger entries."
              columns={[
                { header: "When", cell: (r) => <DateTime value={r.createdAt as string} /> },
                { header: "Type", cell: (r) => <code>{String(r.type)}</code> },
                {
                  header: "Amount",
                  cell: (r) => <BaseAmount base={r.amountBase as string} token={String(r.token)} />,
                },
                { header: "Status", cell: (r) => String(r.status) },
                { header: "Chain", cell: (r) => String(r.chain) },
                {
                  header: "Tx",
                  cell: (r) =>
                    r.explorerUrl ? (
                      <a
                        href={String(r.explorerUrl)}
                        target="_blank"
                        rel="noreferrer"
                        className="text-primary hover:underline"
                      >
                        view
                      </a>
                    ) : (
                      "—"
                    ),
                },
              ]}
            />
          ) : null}
          {part === "notifications" ? (
            <DataTable
              caption="Notifications"
              rows={d.items}
              rowKey={(r) => String(r.id)}
              empty="Nothing sent yet."
              columns={[
                { header: "When", cell: (r) => <DateTime value={r.createdAt as string} /> },
                { header: "Type", cell: (r) => <code>{String(r.notificationType)}</code> },
                { header: "Title", cell: (r) => String(r.title) },
                { header: "Read", cell: (r) => (r.isRead ? "Yes" : "No") },
              ]}
            />
          ) : null}
          {pager(d.meta.total)}
        </div>
      )}
    </Loaded>
  );
}

function UserKeys({ userId }: { userId: string }) {
  const keys = useAdminQuery<Json[]>(`/admin/users/${userId}/api-keys`);
  return (
    <Loaded query={keys}>
      {(rows) => (
        <DataTable
          caption="API keys"
          rows={rows}
          rowKey={(r) => String(r.id)}
          empty="No API keys."
          columns={[
            { header: "Name", cell: (r) => String(r.name) },
            { header: "Prefix", cell: (r) => <code>{String(r.keyPrefix)}…</code> },
            { header: "Scopes", cell: (r) => (r.scopes as string[]).join(", ") || "—" },
            {
              header: "Limits",
              cell: (r) =>
                [
                  r.spendLimitPerJob ? `${String(r.spendLimitPerJob)}/job` : null,
                  r.spendLimitPerDay ? `${String(r.spendLimitPerDay)}/day` : null,
                ]
                  .filter(Boolean)
                  .join(" · ") || "—",
            },
            {
              header: "State",
              cell: (r) =>
                r.isActive
                  ? "Active"
                  : `Revoked ${r.revokedReason ? `(${String(r.revokedReason)})` : ""}`,
            },
            {
              header: "Last used",
              cell: (r) => (r.lastUsedAt ? timeAgo(String(r.lastUsedAt)) : "never"),
            },
          ]}
        />
      )}
    </Loaded>
  );
}
