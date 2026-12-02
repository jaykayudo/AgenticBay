"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { FormError, PasswordInput, StrengthMeter } from "@/components/auth/parts";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { resetPassword } from "@/lib/auth/flows";

function ResetForm() {
  const token = useSearchParams().get("token") ?? "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(
    token ? null : "This reset link is incomplete. Request a new one."
  );

  if (done) {
    return (
      <div className="space-y-4">
        <h1 className="font-display text-3xl font-semibold">Password changed</h1>
        <p className="text-sm text-muted-foreground">
          You were signed out on every device. Sign in with your new password.
        </p>
        <Link
          href="/login"
          className="inline-flex h-10 w-full items-center justify-center rounded-lg bg-primary text-sm font-medium text-primary-foreground"
        >
          Sign in
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <h1 className="font-display text-3xl font-semibold">Choose a new password</h1>
      <form
        className="space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          if (password !== confirm) return setError("The passwords don't match.");
          setBusy(true);
          setError(null);
          try {
            await resetPassword(token, password);
            setDone(true);
          } catch (err) {
            setError(errorMessage(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <FormError message={error} />
        <div className="space-y-1.5">
          <Label htmlFor="password">New password</Label>
          <PasswordInput
            id="password"
            autoComplete="new-password"
            value={password}
            onChange={setPassword}
          />
          <StrengthMeter password={password} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="confirm">Confirm password</Label>
          <PasswordInput
            id="confirm"
            autoComplete="new-password"
            value={confirm}
            onChange={setConfirm}
          />
        </div>
        <Button type="submit" className="h-10 w-full" disabled={busy || !token || !password}>
          {busy ? "Saving…" : "Set new password"}
        </Button>
      </form>
      <Link
        href="/forgot-password"
        className="block text-center text-sm text-muted-foreground hover:text-foreground"
      >
        Request a new link
      </Link>
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <ResetForm />
    </Suspense>
  );
}
