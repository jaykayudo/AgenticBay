"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { CodeInput, CopyButton, QrCode } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  type AdminSignIn,
  type MfaPending,
  adminLogin,
  adminTotpSetup,
  adminVerify,
} from "@/lib/admin/bff";
import { refreshAdminToken, useAdminSession } from "@/lib/admin/session";
import { errorMessage } from "@/lib/api/errors";

type Step =
  | { kind: "password" }
  | { kind: "code"; mfa: MfaPending; recovery: boolean }
  | { kind: "setup"; mfa: MfaPending; secret: string; uri: string }
  | { kind: "codes"; session: AdminSignIn };

function safeNext(value: string | null): string {
  return value && value.startsWith("/admin") && !value.startsWith("//") ? value : "/admin";
}

/** Admin sign-in: password, then TOTP (set up on the first sign-in), or a recovery code. */
export function AdminLogin() {
  const router = useRouter();
  const next = safeNext(useSearchParams().get("next"));
  const signedIn = useAdminSession((s) => s.signedIn);
  const [step, setStep] = useState<Step>({ kind: "password" });
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // Already signed in (the cookie is good): straight to the console
    void refreshAdminToken().then((token) => {
      if (token) router.replace(next);
    });
  }, [router, next]);

  const finish = (session: AdminSignIn) => {
    if (session.recoveryCodes.length > 0) {
      setStep({ kind: "codes", session });
      return;
    }
    signedIn(session);
    router.replace(next);
  };

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(errorMessage(err));
      setCode("");
    } finally {
      setBusy(false);
    }
  };

  const verify = (value: string) =>
    run(async () => {
      if (step.kind !== "code" && step.kind !== "setup") return;
      const recovery = step.kind === "code" && step.recovery;
      finish(await adminVerify(step.mfa.mfaToken, value, recovery));
    });

  return (
    <div className="admin-console flex min-h-screen items-center justify-center bg-background px-4">
      <div className="w-full max-w-sm space-y-5 rounded-xl border bg-card p-6 shadow-sm">
        <div className="space-y-1">
          <p className="flex items-center gap-2">
            <span className="font-display font-semibold">Agentic Bay</span>
            <span className="rounded bg-primary px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-primary-foreground uppercase">
              Admin
            </span>
          </p>
          <h1 className="font-display text-xl font-semibold">
            {step.kind === "password"
              ? "Sign in to the console"
              : step.kind === "setup"
                ? "Set up your authenticator"
                : step.kind === "codes"
                  ? "Save your recovery codes"
                  : step.recovery
                    ? "Use a recovery code"
                    : "Enter your code"}
          </h1>
        </div>

        {step.kind === "password" ? (
          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                const mfa = await adminLogin(email.trim(), password);
                setPassword("");
                if (mfa.totpEnrolled) {
                  setStep({ kind: "code", mfa, recovery: false });
                } else {
                  const setup = await adminTotpSetup(mfa.mfaToken);
                  setStep({ kind: "setup", mfa, secret: setup.secret, uri: setup.otpauthUri });
                }
              });
            }}
          >
            <div className="space-y-1">
              <Label htmlFor="admin-email">Email</Label>
              <Input
                id="admin-email"
                type="email"
                autoComplete="username"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="admin-password">Password</Label>
              <Input
                id="admin-password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            <Button type="submit" className="w-full" disabled={busy}>
              Continue
            </Button>
          </form>
        ) : null}

        {step.kind === "setup" ? (
          <div className="space-y-3">
            <p className="text-muted-foreground">
              Scan this with your authenticator app, or enter the key by hand, then type the code it
              shows.
            </p>
            <QrCode value={step.uri} label="Authenticator setup QR code" className="mx-auto" />
            <div className="flex items-center gap-2 rounded-md border bg-muted/40 px-2 py-1.5">
              <code
                className="min-w-0 flex-1 font-mono text-xs break-all"
                data-testid="totp-secret"
              >
                {step.secret}
              </code>
              <CopyButton value={step.secret} label="Copy key" />
            </div>
            <CodeInput
              value={code}
              onChange={setCode}
              onComplete={verify}
              autoFocus
              invalid={Boolean(error)}
            />
          </div>
        ) : null}

        {step.kind === "code" ? (
          <div className="space-y-3">
            {step.recovery ? (
              <form
                className="space-y-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  void verify(code.trim());
                }}
              >
                <Label htmlFor="recovery-code">Recovery code</Label>
                <Input
                  id="recovery-code"
                  autoComplete="one-time-code"
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                />
                <Button type="submit" className="w-full" disabled={busy || code.trim().length < 6}>
                  Sign in
                </Button>
              </form>
            ) : (
              <>
                <p className="text-muted-foreground">
                  The 6-digit code from your authenticator app.
                </p>
                <CodeInput
                  value={code}
                  onChange={setCode}
                  onComplete={verify}
                  autoFocus
                  invalid={Boolean(error)}
                />
              </>
            )}
            <button
              type="button"
              className="text-primary hover:underline"
              onClick={() => {
                setCode("");
                setError(null);
                setStep({ ...step, recovery: !step.recovery });
              }}
            >
              {step.recovery ? "Use your authenticator instead" : "Use a recovery code"}
            </button>
          </div>
        ) : null}

        {step.kind === "codes" ? (
          <div className="space-y-3">
            <p className="text-muted-foreground">
              Each code signs you in once if you lose your authenticator. They won&apos;t be shown
              again.
            </p>
            <ul
              className="grid grid-cols-2 gap-1 rounded-md border bg-muted/40 p-2 font-mono text-sm"
              data-testid="recovery-codes"
            >
              {step.session.recoveryCodes.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
            <CopyButton value={step.session.recoveryCodes.join("\n")} label="Copy all codes" />
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                className="size-4 accent-primary"
                checked={saved}
                onChange={(e) => setSaved(e.target.checked)}
              />
              I&apos;ve saved these codes somewhere safe
            </label>
            <Button
              className="w-full"
              disabled={!saved}
              onClick={() => {
                signedIn(step.session);
                router.replace(next);
              }}
            >
              Continue to the console
            </Button>
          </div>
        ) : null}

        {error ? (
          <p role="alert" className="text-sm text-status-danger">
            {error}
          </p>
        ) : null}
      </div>
    </div>
  );
}
