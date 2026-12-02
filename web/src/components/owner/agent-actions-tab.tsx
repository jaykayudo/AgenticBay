"use client";

import { AlertTriangle, Info, RefreshCw } from "lucide-react";
import { useState } from "react";

import { ChainLogo, chainName, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { type AgentRead, useAgentActions } from "@/lib/api/owner";
import type { components } from "@/lib/api/schema";
import { compareDecimals } from "@/lib/decimal";

type Diff = components["schemas"]["CapabilitiesRefreshRead"];
type Action = NonNullable<AgentRead["actions"]>[number];

/** The agent's actions, read-only (D-63): the agent's own GET /capabilities is the source
 * of truth; Refresh fetches it again and shows what changed. */
export function ActionsTab({
  agent,
  principalCap,
}: {
  agent: AgentRead;
  principalCap?: string | null;
}) {
  const actions = useAgentActions();
  const [busy, setBusy] = useState(false);
  const [diff, setDiff] = useState<Diff | null>(null);
  const [error, setError] = useState<string | null>(null);
  const list = [...(agent.actions ?? [])].sort(
    (a, b) => Number(b.isActive) - Number(a.isActive) || a.name.localeCompare(b.name)
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start gap-3 rounded-lg border bg-muted/40 p-3 text-sm">
        <Info className="mt-0.5 size-4 shrink-0 text-primary" />
        <p className="flex-1">
          Actions come from your agent&apos;s <code>GET /capabilities</code>. To change one, change
          the agent, then refresh here: we check it the same way as at verification.
        </p>
        <Button
          size="sm"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setError(null);
            try {
              setDiff(await actions.refreshCapabilities(agent.id));
              toast.success("Actions refreshed");
            } catch (err) {
              setError(errorMessage(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <RefreshCw className={busy ? "animate-spin" : undefined} /> Refresh from agent
        </Button>
      </div>
      {error ? (
        <p role="alert" className="rounded-lg bg-status-danger/10 p-3 text-sm text-status-danger">
          Not refreshed: {error}
        </p>
      ) : null}
      {diff ? <DiffSummary diff={diff} /> : null}
      {list.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No actions yet: they appear after verification.
        </p>
      ) : (
        list.map((action) => (
          <ActionSection key={action.id} action={action} principalCap={principalCap} />
        ))
      )}
    </div>
  );
}

function DiffSummary({ diff }: { diff: Diff }) {
  const none = !diff.added.length && !diff.changed.length && !diff.removed.length;
  return (
    <section aria-label="What changed" className="rounded-lg border p-3 text-sm" data-diff>
      {none ? (
        <p>Nothing changed.</p>
      ) : (
        <ul className="space-y-1">
          {diff.added.map((name) => (
            <li key={`a-${name}`}>
              <span className="font-medium text-status-success">Added</span> <code>{name}</code>
            </li>
          ))}
          {diff.changed.map((c) => (
            <li key={`c-${c.name}`}>
              <span className="font-medium text-status-info">Changed</span> <code>{c.name}</code>:{" "}
              {c.fields.join(", ")}
            </li>
          ))}
          {diff.removed.map((name) => (
            <li key={`r-${name}`}>
              <span className="font-medium text-status-danger">Removed</span> <code>{name}</code>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function priceText(pricing: Action["pricing"]): string {
  if (!pricing) return "Free";
  if (pricing.model === "QUOTED") return "Quoted per job";
  return `${String(pricing.amount)} ${String(pricing.token ?? "USDC")}`;
}

function ActionSection({ action, principalCap }: { action: Action; principalCap?: string | null }) {
  const funding = action.funding as {
    max_principal?: string;
    required?: boolean;
    purpose?: string;
  } | null;
  const overCap =
    funding?.max_principal &&
    (!principalCap || compareDecimals(String(funding.max_principal), principalCap) > 0);
  const schema = (action.inputSchema ?? {}) as {
    properties?: Record<string, { type?: string; title?: string; description?: string }>;
    required?: string[];
  };
  const fields = Object.entries(schema.properties ?? {});
  return (
    <section
      aria-label={action.name}
      data-action={action.name}
      className="space-y-3 rounded-xl border bg-card p-4 text-sm"
    >
      <div className="flex flex-wrap items-center gap-2">
        <code className="font-semibold">{action.name}</code>
        <span
          className={
            action.isActive
              ? "rounded-full bg-status-success/12 px-2 py-0.5 text-xs font-semibold text-status-success"
              : "rounded-full bg-status-muted/14 px-2 py-0.5 text-xs font-semibold text-status-muted"
          }
        >
          {action.isActive ? "Active" : "No longer listed"}
        </span>
        <span className="ml-auto font-medium">{priceText(action.pricing)}</span>
      </div>
      <p className="text-muted-foreground">{action.description}</p>
      <dl className="grid gap-3 sm:grid-cols-3">
        <div>
          <dt className="text-xs text-muted-foreground">Accepted on</dt>
          <dd className="flex flex-wrap gap-2">
            {(action.acceptedPayment ?? []).length
              ? (action.acceptedPayment ?? []).map((p, i) => (
                  <span key={i} className="inline-flex items-center gap-1">
                    <ChainLogo chain={String(p.chain)} size={14} /> {chainName(String(p.chain))}
                  </span>
                ))
              : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Max duration</dt>
          <dd>{action.maxDurationMinutes ? `${action.maxDurationMinutes} min` : "—"}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Funding</dt>
          <dd>
            {funding?.max_principal ? (
              <span>
                Up to {String(funding.max_principal)} USDC{" "}
                {funding.required ? "(required)" : "(optional)"}
                <span className="block text-xs text-muted-foreground">
                  Your tier allows {principalCap ? `${principalCap} USDC` : "no funded services"}
                </span>
              </span>
            ) : (
              "None"
            )}
          </dd>
        </div>
      </dl>
      {overCap ? (
        <p className="flex gap-2 rounded-lg bg-status-warning/10 p-2 text-xs text-status-warning">
          <AlertTriangle className="size-3.5 shrink-0" />
          This asks for more principal than your tier allows; invoices above the cap are refused.
          Lower it, or request a tier review.
        </p>
      ) : null}
      <div>
        <p className="mb-1 text-xs text-muted-foreground">Inputs</p>
        {fields.length === 0 ? (
          <p className="text-muted-foreground">None</p>
        ) : (
          <table className="w-full text-left text-xs">
            <thead className="text-muted-foreground">
              <tr>
                <th scope="col" className="py-1 pr-3 font-medium">
                  Field
                </th>
                <th scope="col" className="py-1 pr-3 font-medium">
                  Type
                </th>
                <th scope="col" className="py-1 font-medium">
                  Description
                </th>
              </tr>
            </thead>
            <tbody>
              {fields.map(([name, spec]) => (
                <tr key={name} className="border-t">
                  <td className="py-1 pr-3 font-mono">
                    {spec.title ?? name}
                    {schema.required?.includes(name) ? (
                      <span className="text-status-danger"> *</span>
                    ) : null}
                  </td>
                  <td className="py-1 pr-3">{spec.type ?? "any"}</td>
                  <td className="py-1 text-muted-foreground">{spec.description ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}
