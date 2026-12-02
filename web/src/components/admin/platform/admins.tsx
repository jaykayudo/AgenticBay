"use client";

import { useState } from "react";

import { ConfirmDialog, CopyButton, Modal, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { adminRequest, useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { ROLE_LABEL } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { AdminRole } from "@/lib/admin/types";
import { errorMessage } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";

import { AdminPage, DataTable, Loaded, Panel, Select, useParam } from "../kit";

type AdminItem = components["schemas"]["AdminListItem"];
type Created = components["schemas"]["AdminCreateResponse"];

/** SUPERADMIN: create OPS and FINANCE admins, change roles, deactivate, reset TOTP. */
export function AdminsPage() {
  const me = useAdminSession((s) => s.admin?.id);
  const admins = useAdminQuery<AdminItem[]>("/admin/admins");
  const [createParam, setCreateParam] = useParam("create");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<AdminRole>("OPS");
  const [created, setCreated] = useState<Created | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<{
    admin: AdminItem;
    action: "deactivate" | "reset" | "role";
  } | null>(null);
  const changeRole = useAdminMutation<{ id: string; role: string }>(
    "PATCH",
    (v) => `/admin/admins/${v.id}`,
    (v) => ({ role: v.role })
  );
  const deactivate = useAdminMutation<string>(
    "DELETE",
    (id) => `/admin/admins/${id}`,
    () => undefined
  );
  const resetTotp = useAdminMutation<string>(
    "POST",
    (id) => `/admin/admins/${id}/reset-totp`,
    () => undefined
  );

  return (
    <AdminPage
      title="Admin accounts"
      description="Operations and finance admins. Superadmins are managed with the server CLI only."
      actions={<Button onClick={() => setCreateParam("1")}>Create admin</Button>}
    >
      <Loaded query={admins}>
        {(rows) => (
          <DataTable
            caption="Admin accounts"
            rows={rows}
            rowKey={(a) => a.id}
            columns={[
              { header: "Email", cell: (a) => a.email },
              { header: "Role", cell: (a) => ROLE_LABEL[a.role as AdminRole] ?? a.role },
              { header: "TOTP", cell: (a) => (a.totpEnabled ? "Set up" : "Not yet") },
              {
                header: "Last sign-in",
                cell: (a) => (a.lastLoginAt ? timeAgo(a.lastLoginAt) : "never"),
              },
              { header: "Active", cell: (a) => (a.isActive ? "Yes" : "Deactivated") },
              {
                header: "",
                cell: (a) =>
                  a.role === "SUPERADMIN" || a.id === me || !a.isActive ? (
                    <span className="text-xs text-muted-foreground">
                      {a.role === "SUPERADMIN" ? "CLI only" : ""}
                    </span>
                  ) : (
                    <div className="flex flex-wrap gap-1">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setConfirm({ admin: a, action: "role" })}
                      >
                        Make {a.role === "OPS" ? "finance" : "operations"}
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setConfirm({ admin: a, action: "reset" })}
                      >
                        Reset TOTP
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setConfirm({ admin: a, action: "deactivate" })}
                      >
                        Deactivate
                      </Button>
                    </div>
                  ),
              },
            ]}
          />
        )}
      </Loaded>
      <Panel title="Superadmins">
        <p className="text-muted-foreground">
          On the server: <code>uv run python -m app.cli admin promote-superadmin EMAIL</code>,{" "}
          <code>admin demote EMAIL --role OPS</code>, <code>admin reset-totp EMAIL</code>.
        </p>
      </Panel>

      <Modal
        open={createParam === "1"}
        onOpenChange={(next) => {
          if (!next) {
            setCreateParam("");
            setCreated(null);
            setEmail("");
          }
        }}
        title={created ? "Admin created" : "Create an admin"}
        description={
          created
            ? "Give them this temporary password securely; it's shown only once. They set up TOTP at their first sign-in."
            : undefined
        }
      >
        {created ? (
          <div className="flex items-center gap-2 rounded-md border bg-muted/40 px-2 py-1.5">
            <code className="min-w-0 flex-1 font-mono break-all" data-testid="temporary-password">
              {created.temporaryPassword}
            </code>
            <CopyButton value={created.temporaryPassword} label="Copy password" />
          </div>
        ) : (
          <form
            className="space-y-3"
            onSubmit={async (e) => {
              e.preventDefault();
              setBusy(true);
              try {
                setCreated(
                  await adminRequest<Created>("POST", "/admin/admins", {
                    body: { email: email.trim(), role },
                  })
                );
                await admins.refetch();
              } catch (err) {
                toast.error(errorMessage(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            <div className="space-y-1">
              <Label htmlFor="new-admin-email">Email</Label>
              <Input
                id="new-admin-email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
            <Select
              label="Role"
              value={role}
              onChange={(v) => setRole(v as AdminRole)}
              options={[
                { value: "OPS", label: "Operations" },
                { value: "FINANCE", label: "Finance" },
              ]}
            />
            <Button type="submit" disabled={busy}>
              Create
            </Button>
          </form>
        )}
      </Modal>
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(next) => !next && setConfirm(null)}
        title={
          confirm?.action === "deactivate"
            ? `Deactivate ${confirm.admin.email}?`
            : confirm?.action === "reset"
              ? `Reset ${confirm?.admin.email}'s TOTP?`
              : `Change ${confirm?.admin.email}'s role?`
        }
        description={
          confirm?.action === "deactivate"
            ? "Their sessions end at once and they can't sign in."
            : confirm?.action === "reset"
              ? "Their sessions end; they set up a new authenticator at the next sign-in."
              : `They become ${confirm?.admin.role === "OPS" ? "a finance" : "an operations"} admin.`
        }
        destructive={confirm?.action === "deactivate"}
        confirmLabel="Confirm"
        onConfirm={async () => {
          if (!confirm) return;
          try {
            if (confirm.action === "deactivate") await deactivate.mutateAsync(confirm.admin.id);
            if (confirm.action === "reset") await resetTotp.mutateAsync(confirm.admin.id);
            if (confirm.action === "role")
              await changeRole.mutateAsync({
                id: confirm.admin.id,
                role: confirm.admin.role === "OPS" ? "FINANCE" : "OPS",
              });
            toast.success("Done");
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      />
    </AdminPage>
  );
}

/** Your own admin account: change your password. */
export function AccountPage() {
  const admin = useAdminSession((s) => s.admin);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <AdminPage
      title="Your account"
      description={admin ? `${admin.email} · ${ROLE_LABEL[admin.role]}` : undefined}
    >
      <Panel title="Change your password" className="max-w-md">
        <form
          className="space-y-3"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            try {
              await adminRequest("POST", "/admin/auth/password", {
                body: { currentPassword: current, newPassword: next },
              });
              setCurrent("");
              setNext("");
              toast.success("Password changed; your other sessions ended");
            } catch (err) {
              toast.error(errorMessage(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="current-password">Current password</Label>
            <Input
              id="current-password"
              type="password"
              autoComplete="current-password"
              required
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="new-password">New password</Label>
            <Input
              id="new-password"
              type="password"
              autoComplete="new-password"
              required
              minLength={12}
              value={next}
              onChange={(e) => setNext(e.target.value)}
            />
          </div>
          <Button type="submit" disabled={busy}>
            Change password
          </Button>
        </form>
      </Panel>
    </AdminPage>
  );
}
