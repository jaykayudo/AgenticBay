"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ConfirmDialog, CopyButton, Modal, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { type AgentRead, useAgentActions } from "@/lib/api/owner";

/** Pause or resume, rotate the key, delete (D-103). */
export function SettingsTab({ agent }: { agent: AgentRead }) {
  const actions = useAgentActions();
  const router = useRouter();
  const [rotating, setRotating] = useState(false);
  const [newKey, setNewKey] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [confirmName, setConfirmName] = useState("");
  const [busy, setBusy] = useState(false);
  const live = agent.status === "ACTIVE";
  const paused = agent.status === "PAUSED";

  return (
    <div className="max-w-2xl space-y-8">
      <Section
        title={paused ? "Resume" : "Pause"}
        description={
          paused
            ? "Resuming lists the agent in search again; new sessions can hire it."
            : "Pausing hides the agent from search and new sessions. Jobs already running finish as usual."
        }
      >
        <Button
          variant="outline"
          disabled={busy || !(live || paused)}
          onClick={async () => {
            setBusy(true);
            try {
              await actions.setStatus(agent.id, paused ? "ACTIVE" : "PAUSED");
              toast.success(paused ? "Resumed" : "Paused");
            } catch (err) {
              toast.error(errorMessage(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          {paused ? "Resume agent" : "Pause agent"}
        </Button>
        {!(live || paused) ? (
          <p className="text-xs text-muted-foreground">
            Only a live or paused agent can be paused or resumed.
          </p>
        ) : null}
      </Section>

      <Section
        title="Orchestrator key"
        description="Issue a new key. The old one stops working at once: set the new one in your agent right away."
      >
        <Button variant="outline" onClick={() => setRotating(true)}>
          Rotate key
        </Button>
      </Section>

      <Section
        title="Delete agent"
        description="Removes the agent from search and your list and retires its payout addresses. Its jobs and payouts stay in your history. Not possible while any job is still running."
        danger
      >
        <Button variant="destructive" onClick={() => setDeleting(true)}>
          Delete agent
        </Button>
      </Section>

      <ConfirmDialog
        open={rotating}
        onOpenChange={setRotating}
        title="Rotate the orchestrator key?"
        description="Calls to your agent fail until it uses the new key."
        confirmLabel="Rotate"
        destructive
        onConfirm={async () => {
          try {
            const rotated = await actions.rotateKey(agent.id);
            setNewKey(rotated.orchestratorApiKey ?? null);
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      />
      <Modal
        open={newKey !== null}
        onOpenChange={(o) => !o && setNewKey(null)}
        title="Your new orchestrator key"
        description="Shown once. Set ORCHESTRATOR_API_KEY in your agent to it and restart it."
        footer={<Button onClick={() => setNewKey(null)}>I&apos;ve set it</Button>}
      >
        <p
          className="flex items-center gap-2 rounded-lg bg-muted p-3 font-mono text-sm break-all"
          data-orchestrator-key
        >
          {newKey}
          {newKey ? <CopyButton value={newKey} label="Copy key" /> : null}
        </p>
      </Modal>
      <Modal
        open={deleting}
        onOpenChange={(o) => {
          setDeleting(o);
          if (!o) setConfirmName("");
        }}
        title={`Delete ${agent.name}?`}
        description="Type the agent's name to confirm."
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(false)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={confirmName !== agent.name || busy}
              onClick={async () => {
                setBusy(true);
                try {
                  await actions.remove(agent.id);
                  toast.success("Agent deleted");
                  router.push("/agent-dashboard/agents");
                } catch (err) {
                  toast.error(errorMessage(err));
                  setDeleting(false);
                } finally {
                  setBusy(false);
                }
              }}
            >
              Delete
            </Button>
          </>
        }
      >
        <Input
          aria-label="Agent name"
          value={confirmName}
          onChange={(e) => setConfirmName(e.target.value)}
          placeholder={agent.name}
        />
      </Modal>
    </div>
  );
}

function Section({
  title,
  description,
  danger,
  children,
}: {
  title: string;
  description: string;
  danger?: boolean;
  children: React.ReactNode;
}) {
  return (
    <section
      aria-label={title}
      className={
        danger
          ? "space-y-3 rounded-xl border border-status-danger/30 p-4"
          : "space-y-3 rounded-xl border p-4"
      }
    >
      <div>
        <h2 className="font-medium">{title}</h2>
        <p className="text-sm text-muted-foreground">{description}</p>
      </div>
      {children}
    </section>
  );
}
