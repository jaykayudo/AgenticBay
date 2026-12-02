"use client";

import { useState } from "react";

import { Modal } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { useMe, useUpdateMe } from "@/lib/api/queries";

/** New email-code and Google users without a first name are asked once (D-94). */
export function FirstNamePrompt() {
  const { data: me } = useMe();
  const update = useUpdateMe();
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [dismissed, setDismissed] = useState(false);
  const open = Boolean(me && !me.firstName && !dismissed);

  return (
    <Modal
      open={open}
      onOpenChange={(next) => !next && setDismissed(true)}
      title="What should we call you?"
      description="Your name appears on your profile and in emails. Only you and support see your username."
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (!first.trim()) return;
          update.mutate({ firstName: first.trim(), lastName: last.trim() || null });
        }}
      >
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="fn-first">First name</Label>
            <Input
              id="fn-first"
              autoFocus
              required
              value={first}
              onChange={(e) => setFirst(e.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="fn-last">Last name (optional)</Label>
            <Input id="fn-last" value={last} onChange={(e) => setLast(e.target.value)} />
          </div>
        </div>
        {update.error ? (
          <p className="text-sm text-status-danger">{errorMessage(update.error)}</p>
        ) : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => setDismissed(true)}>
            Later
          </Button>
          <Button type="submit" disabled={!first.trim() || update.isPending}>
            Save
          </Button>
        </div>
      </form>
    </Modal>
  );
}
