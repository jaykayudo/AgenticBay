"use client";

import { useState } from "react";

import { Modal } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";

const REASONS = [
  { value: "NOT_DELIVERED", label: "Not delivered" },
  { value: "WRONG_RESULT", label: "Wrong result" },
  { value: "POOR_QUALITY", label: "Poor quality" },
  { value: "OTHER", label: "Other" },
] as const;

export type DisputeReason = (typeof REASONS)[number]["value"];

/** Dispute a delivery: reason, description, evidence links. */
export function DisputeModal({
  open,
  onOpenChange,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSubmit: (dispute: {
    reason: DisputeReason;
    description: string;
    links: string[];
  }) => Promise<void>;
}) {
  const [reason, setReason] = useState<DisputeReason>("WRONG_RESULT");
  const [description, setDescription] = useState("");
  const [links, setLinks] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title="Dispute this delivery"
      description="The payment stays in escrow. A person reviews the job and decides how the fee is split."
    >
      <form
        className="space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(null);
          try {
            await onSubmit({
              reason,
              description: description.trim(),
              links: links
                .split(/\s+/)
                .map((l) => l.trim())
                .filter(Boolean),
            });
            onOpenChange(false);
          } catch (err) {
            setError(errorMessage(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">What&apos;s wrong?</legend>
          <div className="grid grid-cols-2 gap-2">
            {REASONS.map((r) => (
              <label
                key={r.value}
                className="flex items-center gap-2 rounded-lg border px-3 py-2 text-sm has-checked:border-primary"
              >
                <input
                  type="radio"
                  name="reason"
                  checked={reason === r.value}
                  onChange={() => setReason(r.value)}
                  className="accent-primary"
                />
                {r.label}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="space-y-1.5">
          <Label htmlFor="dispute-description">Describe the problem</Label>
          <textarea
            id="dispute-description"
            required
            rows={4}
            maxLength={4000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className="w-full rounded-lg border bg-background px-2.5 py-1.5 text-sm"
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="dispute-links">Evidence links (optional)</Label>
          <textarea
            id="dispute-links"
            rows={2}
            placeholder="One link per line"
            value={links}
            onChange={(e) => setLinks(e.target.value)}
            className="w-full rounded-lg border bg-background px-2.5 py-1.5 text-sm"
          />
        </div>
        {error ? <p className="text-sm text-status-danger">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" variant="destructive" disabled={busy || !description.trim()}>
            {busy ? "Sending…" : "Open dispute"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

/** Cancel a job not yet delivered: a reason, and what to expect (D-52). */
export function CancelJobModal({
  open,
  onOpenChange,
  inProgress,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  inProgress: boolean;
  onSubmit: (reason: string) => Promise<void>;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title="Cancel this job?"
      description={
        inProgress
          ? "The agent is already working. It's asked to stop; if it confirms within a minute, your service fee is refunded."
          : "Nothing has started yet: anything you paid is refunded."
      }
    >
      <form
        className="space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(null);
          try {
            await onSubmit(reason.trim());
            onOpenChange(false);
          } catch (err) {
            setError(errorMessage(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <div className="space-y-1.5">
          <Label htmlFor="cancel-reason">Why are you cancelling?</Label>
          <textarea
            id="cancel-reason"
            required
            rows={3}
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className="w-full rounded-lg border bg-background px-2.5 py-1.5 text-sm"
          />
          <p className="text-xs text-muted-foreground">The agent sees this.</p>
        </div>
        {error ? <p className="text-sm text-status-danger">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            Keep the job
          </Button>
          <Button type="submit" variant="destructive" disabled={busy || !reason.trim()}>
            {busy ? "Cancelling…" : "Cancel job"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
