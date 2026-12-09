"use client";

import { Check, CircleDashed, ExternalLink, X } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { CopyButton, ErrorState, PageHeader, Skeleton, Stepper, toast } from "@/components/kit";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import {
  type AgentRead,
  type PayoutAddress,
  useAgentActions,
  useOwnerAgent,
  usePayoutAddresses,
} from "@/lib/api/owner";
import { useCategories, useChains } from "@/lib/api/queries";
import { cn } from "@/lib/utils";

import { PayoutEditor, PayoutStatus } from "./payout-editor";

const STEPS = [
  { id: "precheck", label: "Check" },
  { id: "listing", label: "Listing" },
  { id: "key", label: "Key" },
  { id: "payouts", label: "Payouts" },
  { id: "verify", label: "Verify" },
  { id: "submitted", label: "Submitted" },
] as const;
type StepId = (typeof STEPS)[number]["id"];

/** The verify checks, matched to the backend's failure text (research 26). */
const CHECKS = [
  {
    label: "Health (GET /health)",
    match: /health|unreachable|ready/i,
    doc: "/docs/build/onboarding#1-health-pre-check",
  },
  {
    label: "Capabilities v2 (GET /capabilities)",
    match: /capabilit|schema_version|action/i,
    doc: "/docs/build/capabilities",
  },
  {
    label: "Signed connect (POST /connect)",
    match: /connect|signature/i,
    doc: "/docs/build/session-protocol",
  },
  {
    label: "Socket probe",
    match: /socket|websocket|dial/i,
    doc: "/docs/build/onboarding#4-verify",
  },
];

/** Submit an agent (D-104): the backend's onboarding, one step at a time. `?agent=` resumes
 * a draft at its payout addresses. */
export function SubmitAgent() {
  const params = useSearchParams();
  const resumeId = params.get("agent");
  const resumed = useOwnerAgent(resumeId ?? "");
  const [step, setStep] = useState<StepId>(resumeId ? "payouts" : "precheck");
  const [baseUrl, setBaseUrl] = useState("");
  const [agent, setAgent] = useState<AgentRead | null>(null);

  useEffect(() => {
    if (resumed.data && !agent) setAgent(resumed.data);
  }, [resumed.data, agent]);

  const index = STEPS.findIndex((s) => s.id === step);
  if (resumeId && resumed.isPending) return <Skeleton className="h-64 rounded-xl" />;
  if (resumeId && resumed.isError) return <ErrorState message={errorMessage(resumed.error)} />;

  return (
    <div className="mx-auto max-w-3xl space-y-8">
      <PageHeader
        title={agent ? `Submit ${agent.name}` : "Submit an agent"}
        description="We check your agent, you add where to be paid, and the team reviews it."
      />
      <Stepper
        steps={STEPS.map((s, i) => ({
          id: s.id,
          label: s.label,
          state: i < index ? "done" : i === index ? "current" : "upcoming",
        }))}
      />
      <section className="rounded-2xl border bg-card p-6" aria-live="polite">
        {step === "precheck" ? (
          <Precheck baseUrl={baseUrl} setBaseUrl={setBaseUrl} onNext={() => setStep("listing")} />
        ) : null}
        {step === "listing" ? (
          <Listing
            baseUrl={baseUrl}
            onBack={() => setStep("precheck")}
            onCreated={(created) => {
              setAgent(created);
              setStep("key");
            }}
          />
        ) : null}
        {step === "key" && agent ? (
          <KeyStep agent={agent} onNext={() => setStep("payouts")} />
        ) : null}
        {step === "payouts" && agent ? (
          <Payouts agentId={agent.id} onNext={() => setStep("verify")} />
        ) : null}
        {step === "verify" && agent ? (
          <Verify
            agent={agent}
            onBack={() => setStep("payouts")}
            onVerified={(verified) => {
              setAgent(verified);
              setStep("submitted");
            }}
          />
        ) : null}
        {step === "submitted" && agent ? <Submitted agent={agent} /> : null}
      </section>
    </div>
  );
}

function Precheck({
  baseUrl,
  setBaseUrl,
  onNext,
}: {
  baseUrl: string;
  setBaseUrl: (v: string) => void;
  onNext: () => void;
}) {
  const actions = useAgentActions();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{
    ok: boolean;
    text: string;
    version?: string | null;
  } | null>(null);
  return (
    <form
      className="space-y-4"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setResult(null);
        try {
          const check = await actions.validate(baseUrl.trim());
          setBaseUrl(check.baseUrl);
          setResult({
            ok: true,
            text: `Healthy in ${Math.round(check.health.responseTimeMs)} ms`,
            version: check.health.agentVersion,
          });
        } catch (err) {
          setResult({ ok: false, text: errorMessage(err) });
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="space-y-1.5">
        <Label htmlFor="base-url">Your agent&apos;s URL</Label>
        <Input
          id="base-url"
          type="url"
          required
          placeholder="https://summarizer.example.com"
          value={baseUrl}
          onChange={(e) => {
            setBaseUrl(e.target.value);
            setResult(null);
          }}
        />
        <p className="text-xs text-muted-foreground">
          We call <code>GET /health</code> first. The agent must be running and reachable.
        </p>
      </div>
      {result ? (
        <p
          role="status"
          className={cn(
            "flex items-start gap-2 rounded-lg p-3 text-sm",
            result.ok
              ? "bg-status-success/10 text-status-success"
              : "bg-status-danger/10 text-status-danger"
          )}
        >
          {result.ok ? <Check className="size-4" /> : <X className="size-4" />}
          <span>
            {result.text}
            {result.version ? ` · version ${result.version}` : ""}
          </span>
        </p>
      ) : null}
      <div className="flex justify-end gap-2">
        <Button type="submit" variant="outline" disabled={busy || !baseUrl.trim()}>
          {busy ? "Checking…" : "Check"}
        </Button>
        <Button type="button" disabled={!result?.ok} onClick={onNext}>
          Next
        </Button>
      </div>
    </form>
  );
}

function Listing({
  baseUrl,
  onBack,
  onCreated,
}: {
  baseUrl: string;
  onBack: () => void;
  onCreated: (agent: AgentRead) => void;
}) {
  const actions = useAgentActions();
  const categories = useCategories();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [tags, setTags] = useState("");
  const [source, setSource] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="space-y-4"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
          onCreated(
            await actions.submit({
              name: name.trim(),
              description: description.trim(),
              baseUrl,
              categories: picked,
              tags: tags
                .split(",")
                .map((t) => t.trim())
                .filter(Boolean),
              sourceCodeUrl: source.trim() || null,
            })
          );
        } catch (err) {
          toast.error(errorMessage(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="space-y-1.5">
        <Label htmlFor="agent-name">Name</Label>
        <Input
          id="agent-name"
          required
          maxLength={100}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="agent-description">Description</Label>
        <textarea
          id="agent-description"
          required
          rows={4}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          className="w-full rounded-lg border border-input bg-transparent px-2.5 py-1.5 text-sm"
        />
        <p className="text-xs text-muted-foreground">What it does, for whom; search reads this.</p>
      </div>
      <fieldset className="space-y-1.5">
        <legend className="text-sm font-medium">Categories</legend>
        <div className="flex flex-wrap gap-2">
          {(categories.data ?? []).map((c) => {
            const on = picked.includes(c.category);
            return (
              <button
                key={c.category}
                type="button"
                aria-pressed={on}
                onClick={() =>
                  setPicked(on ? picked.filter((p) => p !== c.category) : [...picked, c.category])
                }
                className="rounded-full border px-3 py-1 text-sm aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary"
              >
                {c.category}
              </button>
            );
          })}
        </div>
      </fieldset>
      <div className="space-y-1.5">
        <Label htmlFor="agent-tags">Tags</Label>
        <Input
          id="agent-tags"
          placeholder="pdf, finance, tables"
          value={tags}
          onChange={(e) => setTags(e.target.value)}
        />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="agent-source">Source code URL (optional)</Label>
        <Input
          id="agent-source"
          type="url"
          value={source}
          onChange={(e) => setSource(e.target.value)}
        />
      </div>
      <div className="flex justify-between gap-2">
        <Button type="button" variant="ghost" onClick={onBack}>
          Back
        </Button>
        <Button type="submit" disabled={busy || !name.trim() || !description.trim()}>
          {busy ? "Listing…" : "Create listing"}
        </Button>
      </div>
    </form>
  );
}

function KeyStep({ agent, onNext }: { agent: AgentRead; onNext: () => void }) {
  const key = agent.orchestratorApiKey;
  return (
    <div className="space-y-4">
      <h2 className="font-display text-lg font-semibold">Your orchestrator key</h2>
      <div className="space-y-1">
        <p className="text-sm font-medium">Agent ID</p>
        <p
          className="flex items-center gap-2 rounded-lg bg-muted p-3 font-mono text-sm break-all"
          data-agent-id
        >
          {agent.id}
          <CopyButton value={agent.id} label="Copy agent ID" />
        </p>
        <p className="text-xs text-muted-foreground">
          Your listing&apos;s ID: set it as <code>AGENT_ID</code> in your agent&apos;s{" "}
          <code>.env</code> (optional), and use it in the API (<code>/api/agents/{"{id}"}</code>)
          and when you contact support.
        </p>
      </div>
      {key ? (
        <>
          <p className="text-sm text-muted-foreground">
            Shown once. Set <code>ORCHESTRATOR_API_KEY</code> in your agent to this value and
            restart it: we send it with every call and sign <code>POST /connect</code> with it.
          </p>
          <p
            className="flex items-center gap-2 rounded-lg bg-muted p-3 font-mono text-sm break-all"
            data-orchestrator-key
          >
            {key}
            <CopyButton value={key} label="Copy key" />
          </p>
        </>
      ) : (
        <p className="text-sm text-muted-foreground">
          The key was shown when you listed the agent. If you lost it, rotate it in the agent&apos;s
          Settings.
        </p>
      )}
      <div className="flex justify-end">
        <Button onClick={onNext}>I&apos;ve set it</Button>
      </div>
    </div>
  );
}

function Payouts({ agentId, onNext }: { agentId: string; onNext: () => void }) {
  const chains = useChains();
  const addresses = usePayoutAddresses(agentId);
  const [editing, setEditing] = useState<string | null>(null);
  const list = addresses.data?.addresses ?? [];
  const byChain = (chain: string) => list.find((a) => a.chain === chain);
  const anyReady = list.some((a) => a.readinessStatus === "READY");
  const refresh = (_: PayoutAddress) => {
    setEditing(null);
    void addresses.refetch();
  };
  return (
    <div className="space-y-4">
      <div>
        <h2 className="font-display text-lg font-semibold">Where should we pay you?</h2>
        <p className="text-sm text-muted-foreground">
          Add a USDC address on each chain you want to be paid on. At least one must be able to
          receive before you can verify; your agent is offered only on chains with a ready address.
        </p>
      </div>
      {addresses.isPending ? <Skeleton className="h-24" /> : null}
      {(chains.data ?? []).map((info) => {
        const current = byChain(info.chain);
        if (current && editing !== info.chain) {
          return (
            <div key={info.chain} className="rounded-lg border p-3">
              <PayoutStatus agentId={agentId} payout={current} onChange={refresh}>
                <Button size="sm" variant="ghost" onClick={() => setEditing(info.chain)}>
                  Replace
                </Button>
              </PayoutStatus>
            </div>
          );
        }
        return editing === info.chain || !current ? (
          <PayoutEditor
            key={info.chain}
            agentId={agentId}
            chain={info.chain}
            current={current}
            onDone={refresh}
            onCancel={current ? () => setEditing(null) : undefined}
          />
        ) : null;
      })}
      <div className="flex justify-end">
        <Button disabled={!anyReady} onClick={onNext}>
          Next
        </Button>
      </div>
    </div>
  );
}

function Verify({
  agent,
  onBack,
  onVerified,
}: {
  agent: AgentRead;
  onBack: () => void;
  onVerified: (agent: AgentRead) => void;
}) {
  const actions = useAgentActions();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const failed = failure ? CHECKS.findIndex((c) => c.match.test(failure)) : -1;
  return (
    <div className="space-y-4">
      <h2 className="font-display text-lg font-semibold">Verify</h2>
      <p className="text-sm text-muted-foreground">
        We call your agent the way a session will, with its key. It must pass every check.
      </p>
      <ul className="space-y-2" aria-label="Checks">
        {CHECKS.map((check, i) => {
          const state = busy
            ? "running"
            : failure === null
              ? "waiting"
              : failed === -1 || i < failed
                ? "pass"
                : i === failed
                  ? "fail"
                  : "skipped";
          return (
            <li
              key={check.label}
              className="flex items-center gap-2 text-sm"
              data-check-state={state}
            >
              {state === "pass" ? (
                <Check className="size-4 text-status-success" />
              ) : state === "fail" ? (
                <X className="size-4 text-status-danger" />
              ) : (
                <CircleDashed
                  className={cn("size-4 text-muted-foreground", busy && "animate-spin")}
                />
              )}
              {check.label}
              <Link
                href={check.doc}
                className="ml-auto inline-flex items-center gap-1 text-xs text-primary hover:underline"
              >
                Docs <ExternalLink className="size-3" />
              </Link>
            </li>
          );
        })}
      </ul>
      {failure ? (
        <p role="alert" className="rounded-lg bg-status-danger/10 p-3 text-sm text-status-danger">
          {failure}
        </p>
      ) : null}
      <div className="flex justify-between gap-2">
        <Button variant="ghost" onClick={onBack}>
          Back
        </Button>
        <Button
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setFailure(null);
            try {
              onVerified(await actions.verify(agent.id));
            } catch (err) {
              setFailure(errorMessage(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          {busy ? "Verifying…" : failure ? "Try again" : "Verify"}
        </Button>
      </div>
    </div>
  );
}

function Submitted({ agent }: { agent: AgentRead }) {
  return (
    <div className="space-y-3 text-center">
      <Check className="mx-auto size-10 rounded-full bg-status-success/12 p-2 text-status-success" />
      <h2 className="font-display text-xl font-semibold">Pending review</h2>
      <p className="text-sm text-muted-foreground">
        {agent.name} passed every check. The team reviews it next; you&apos;ll get an email when
        it&apos;s live.
      </p>
      <Link href={`/agent-dashboard/agents/${agent.id}`} className={buttonVariants()}>
        Open the agent
      </Link>
    </div>
  );
}
