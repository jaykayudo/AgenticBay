"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import {
  CodeStep,
  FormError,
  GitHubButton,
  GoogleButton,
  OrDivider,
  PasswordInput,
  StrengthMeter,
} from "@/components/auth/parts";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, errorMessage } from "@/lib/api/errors";
import { register, safeNext, signIn } from "@/lib/auth/flows";

export function RegisterForm() {
  const router = useRouter();
  const params = useSearchParams();
  const next = params.get("next");
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [email, setEmail] = useState(params.get("email") ?? "");
  const [password, setPassword] = useState("");
  const [terms, setTerms] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<React.ReactNode | null>(null);
  const [fields, setFields] = useState<Record<string, string>>({});
  const [step, setStep] = useState<"form" | "code">("form");

  const send = () =>
    register({
      email: email.trim(),
      password,
      firstName: first.trim(),
      lastName: last.trim() || null,
    });

  if (step === "code") {
    return (
      <CodeStep
        email={email}
        onBack={() => setStep("form")}
        onResend={send}
        onSubmit={async (code) => {
          const result = await signIn("password/verify-email", { email: email.trim(), code });
          router.replace(safeNext(result.next ?? next));
        }}
      />
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-display text-3xl font-semibold">Create your account</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          Already have one?{" "}
          <Link
            href={next ? `/login?next=${encodeURIComponent(next)}` : "/login"}
            className="text-primary underline underline-offset-2"
          >
            Sign in
          </Link>
        </p>
      </div>
      <div className="space-y-2">
        <GoogleButton next={next} />
        <GitHubButton next={next} />
      </div>
      <OrDivider />
      <form
        noValidate
        className="space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!first.trim()) return setFields({ firstName: "Enter your first name." });
          if (!terms) return setFields({ terms: "Accept the terms to continue." });
          setBusy(true);
          setError(null);
          setFields({});
          try {
            await send();
            setStep("code");
          } catch (err) {
            if (err instanceof ApiError && err.code === "EMAIL_TAKEN") {
              setError(
                <>
                  An account with this email exists.{" "}
                  <Link
                    href={`/login?email=${encodeURIComponent(email.trim())}${next ? `&next=${encodeURIComponent(next)}` : ""}`}
                    className="font-semibold text-primary underline underline-offset-2"
                  >
                    Sign in instead
                  </Link>
                </>
              );
            } else {
              setError(errorMessage(err));
              if (err instanceof ApiError) setFields(err.fields);
            }
          } finally {
            setBusy(false);
          }
        }}
      >
        <FormError message={error} />
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="first">First name</Label>
            <Input
              id="first"
              autoComplete="given-name"
              value={first}
              aria-invalid={!!fields.firstName || undefined}
              onChange={(e) => setFirst(e.target.value)}
              className="h-10"
              required
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="last">
              Last name <span className="font-normal text-muted-foreground">(optional)</span>
            </Label>
            <Input
              id="last"
              autoComplete="family-name"
              value={last}
              onChange={(e) => setLast(e.target.value)}
              className="h-10"
            />
          </div>
        </div>
        {fields.firstName ? (
          <p className="-mt-2 text-xs text-status-danger">{fields.firstName}</p>
        ) : null}
        <div className="space-y-1.5">
          <Label htmlFor="email">Email</Label>
          <Input
            id="email"
            type="email"
            autoComplete="email"
            value={email}
            aria-invalid={!!fields.email || undefined}
            onChange={(e) => setEmail(e.target.value)}
            className="h-10"
            required
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="password">Password</Label>
          <PasswordInput
            id="password"
            autoComplete="new-password"
            value={password}
            onChange={setPassword}
            invalid={!!fields.password}
          />
          <StrengthMeter password={password} />
        </div>
        <label className="flex items-start gap-2 text-sm">
          <input
            type="checkbox"
            checked={terms}
            onChange={(e) => setTerms(e.target.checked)}
            className="mt-0.5 size-4 accent-primary"
          />
          <span>
            I agree to the{" "}
            <Link href="/terms" className="text-primary underline underline-offset-2">
              Terms
            </Link>{" "}
            and{" "}
            <Link href="/privacy" className="text-primary underline underline-offset-2">
              Privacy policy
            </Link>
            .
          </span>
        </label>
        {fields.terms ? <p className="-mt-2 text-xs text-status-danger">{fields.terms}</p> : null}
        <Button type="submit" className="h-10 w-full" disabled={busy || !email || !password}>
          {busy ? "Creating…" : "Create account"}
        </Button>
      </form>
    </div>
  );
}
