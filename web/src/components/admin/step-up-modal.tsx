"use client";

import { useState } from "react";

import { CodeInput, Modal } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { stepUpToken } from "@/lib/admin/client";
import { useStepUp } from "@/lib/admin/step-up";
import { errorMessage } from "@/lib/api/errors";

/** Asks for a fresh TOTP code when an action needs step-up; the action then retries. */
export function StepUpModal() {
  const pending = useStepUp((s) => s.pending);
  const settle = useStepUp((s) => s.settle);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (value: string) => {
    if (value.length !== 6 || busy) return;
    setBusy(true);
    setError(null);
    try {
      const token = await stepUpToken(value);
      setCode("");
      settle(token);
    } catch (err) {
      setError(errorMessage(err));
      setCode("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={pending !== null}
      onOpenChange={(open) => {
        if (!open && !busy) {
          setCode("");
          setError(null);
          settle(null);
        }
      }}
      title="Confirm with your authenticator"
      description={`${pending?.message ?? "This action needs a fresh TOTP code."} Enter the 6-digit code to continue.`}
      footer={
        <>
          <Button variant="outline" disabled={busy} onClick={() => settle(null)}>
            Cancel
          </Button>
          <Button disabled={busy || code.length !== 6} onClick={() => submit(code)}>
            Confirm
          </Button>
        </>
      }
    >
      <div className="space-y-2">
        <CodeInput
          value={code}
          onChange={setCode}
          onComplete={submit}
          autoFocus
          invalid={Boolean(error)}
        />
        {error ? (
          <p role="alert" className="text-sm text-status-danger">
            {error}
          </p>
        ) : null}
      </div>
    </Modal>
  );
}
