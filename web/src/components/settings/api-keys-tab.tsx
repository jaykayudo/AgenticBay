"use client";

import { KeyRound } from "lucide-react";
import { useState } from "react";

import {
  ConfirmDialog,
  CopyButton,
  EmptyState,
  ErrorState,
  Modal,
  Skeleton,
  timeAgo,
  toast,
} from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import {
  useApiKeyLimits,
  useApiKeys,
  useCreateApiKey,
  useRevokeApiKey,
  useRotateApiKey,
} from "@/lib/api/queries";
import type { ApiKey } from "@/lib/api/types";

const SCOPES = [
  { value: "agents:read", label: "Search agents" },
  { value: "sessions:write", label: "Run sessions and jobs" },
  { value: "payments:write", label: "Pay invoices" },
  { value: "wallets:read", label: "Read wallets" },
] as const;
const MODE_LABEL: Record<string, string> = {
  LOCAL: "Local",
  DEMO: "Demo",
  TESTNET: "Testnet",
  MAINNET: "Live",
};

export function ApiKeysTab() {
  const list = useApiKeys();
  const limits = useApiKeyLimits();
  const [creating, setCreating] = useState(false);
  const [secret, setSecret] = useState<{ key: string; warning: string } | null>(null);
  const active = list.data?.filter((k) => k.is_active).length ?? 0;
  const max = limits.data?.max_active_keys;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="font-display text-lg font-semibold">API keys</h2>
          <p className="text-sm text-muted-foreground">
            Let your own agent call the external API (<code className="font-mono">/external/v1</code>).
            {max !== undefined ? ` ${active} of ${max} active keys used.` : ""}
          </p>
        </div>
        <Button onClick={() => setCreating(true)} disabled={max !== undefined && active >= max}>
          Create key
        </Button>
      </div>
      {list.isPending ? (
        <Skeleton className="h-40" />
      ) : list.isError ? (
        <ErrorState message={errorMessage(list.error)} onRetry={() => list.refetch()} />
      ) : list.data.length === 0 ? (
        <EmptyState
          icon={<KeyRound className="size-8" />}
          title="No API keys yet"
          description="Create a key to call the API from your own code."
          action={<Button onClick={() => setCreating(true)}>Create key</Button>}
        />
      ) : (
        <ul className="divide-y rounded-xl border">
          {list.data.map((key) => (
            <KeyRow key={key.id} apiKey={key} onRotated={setSecret} />
          ))}
        </ul>
      )}
      {creating ? (
        <CreateKeyModal
          onClose={() => setCreating(false)}
          onCreated={(created) => {
            setCreating(false);
            setSecret(created);
          }}
        />
      ) : null}
      <Modal
        open={secret !== null}
        onOpenChange={(open) => !open && setSecret(null)}
        title="Copy your key now"
        description={secret?.warning ?? "This is the only time the full key is shown."}
        footer={<Button onClick={() => setSecret(null)}>I&apos;ve saved it</Button>}
      >
        {secret ? (
          <div className="flex items-center gap-2 rounded-lg border bg-muted/50 px-3 py-2">
            <code className="min-w-0 flex-1 font-mono text-sm break-all">{secret.key}</code>
            <CopyButton value={secret.key} label="Copy key" />
          </div>
        ) : null}
      </Modal>
    </div>
  );
}

function KeyRow({
  apiKey,
  onRotated,
}: {
  apiKey: ApiKey;
  onRotated: (s: { key: string; warning: string }) => void;
}) {
  const rotate = useRotateApiKey();
  const revoke = useRevokeApiKey();
  const [confirm, setConfirm] = useState<"rotate" | "revoke" | null>(null);

  return (
    <li className="flex flex-wrap items-center gap-3 px-4 py-3.5">
      <div className="min-w-0 flex-1">
        <p className="font-medium">
          {apiKey.name}
          <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-xs font-semibold text-muted-foreground">
            {MODE_LABEL[apiKey.network_mode ?? ""] ?? "Legacy"}
          </span>
          {!apiKey.is_active ? (
            <span className="ml-2 rounded-full bg-status-muted/14 px-2 py-0.5 text-xs font-semibold text-status-muted">
              Revoked
            </span>
          ) : null}
        </p>
        <p className="text-xs text-muted-foreground">
          <code className="font-mono">{apiKey.key_prefix}…</code> ·{" "}
          {apiKey.scopes.map(String).join(", ") || "no scopes"} · used {apiKey.usage_count} times
          {apiKey.last_used_at ? ` · last ${timeAgo(apiKey.last_used_at)}` : " · never used"}
          {apiKey.expires_at
            ? ` · expires ${new Date(apiKey.expires_at).toLocaleDateString()}`
            : ""}
        </p>
      </div>
      {apiKey.is_active ? (
        <div className="flex gap-1">
          <Button variant="ghost" size="sm" onClick={() => setConfirm("rotate")}>
            Rotate
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="text-status-danger"
            onClick={() => setConfirm("revoke")}
          >
            Revoke
          </Button>
        </div>
      ) : null}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={confirm === "rotate" ? `Rotate "${apiKey.name}"?` : `Revoke "${apiKey.name}"?`}
        description={
          confirm === "rotate"
            ? "You get a new secret and the old one stops working."
            : "Anything using this key stops working. This can't be undone."
        }
        confirmLabel={confirm === "rotate" ? "Rotate" : "Revoke"}
        destructive={confirm === "revoke"}
        onConfirm={async () => {
          try {
            if (confirm === "rotate") {
              const created = await rotate.mutateAsync(apiKey.id);
              onRotated({ key: created.key, warning: created.warning });
            } else {
              await revoke.mutateAsync(apiKey.id);
              toast.success("Key revoked");
            }
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      />
    </li>
  );
}

function CreateKeyModal({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (secret: { key: string; warning: string }) => void;
}) {
  const create = useCreateApiKey();
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>(["agents:read", "sessions:write"]);
  const [expires, setExpires] = useState("");
  const [error, setError] = useState<string | null>(null);

  return (
    <Modal open onOpenChange={(open) => !open && onClose()} title="Create an API key">
      <form
        className="space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setError(null);
          try {
            const created = await create.mutateAsync({
              name: name.trim(),
              scopes,
              expires_in_days: expires ? Number(expires) : null,
            });
            onCreated({ key: created.key, warning: created.warning });
          } catch (err) {
            setError(errorMessage(err));
          }
        }}
      >
        <div className="space-y-1.5">
          <Label htmlFor="key-name">Name</Label>
          <Input
            id="key-name"
            required
            autoFocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="My research agent"
          />
        </div>
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Scopes</legend>
          <div className="grid grid-cols-2 gap-2">
            {SCOPES.map((p) => (
              <label key={p.value} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  className="size-4 accent-primary"
                  checked={scopes.includes(p.value)}
                  onChange={(e) =>
                    setScopes((cur) =>
                      e.target.checked ? [...cur, p.value] : cur.filter((v) => v !== p.value)
                    )
                  }
                />
                {p.label}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="space-y-1.5">
          <Label htmlFor="key-expires">Expires after (days)</Label>
          <Input
            id="key-expires"
            inputMode="numeric"
            placeholder="Never"
            value={expires}
            onChange={(e) => setExpires(e.target.value.replace(/\D/g, ""))}
          />
        </div>
        {error ? <p className="text-sm text-status-danger">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            disabled={create.isPending || !name.trim() || scopes.length === 0}
          >
            Create key
          </Button>
        </div>
      </form>
    </Modal>
  );
}
