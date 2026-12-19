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
} from "@/components/auth/parts";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { safeNext, sendEmailCode, signIn } from "@/lib/auth/flows";

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const next = params.get("next");
  const [email, setEmail] = useState(params.get("email") ?? "");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<"password" | "code" | null>(null);
  const [error, setError] = useState<string | null>(params.get("error"));
  const [step, setStep] = useState<"form" | "code">("form");

  if (step === "code") {
    return (
      <CodeStep
        title="Sign in with a code"
        email={email}
        onBack={() => setStep("form")}
        onResend={() => sendEmailCode(email.trim())}
        onSubmit={async (code) => {
          const result = await signIn("email/verify-otp", { email: email.trim(), code });
          router.replace(safeNext(result.next ?? next));
        }}
      />
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-display text-3xl font-semibold">Welcome back</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          New here?{" "}
          <Link
            href={next ? `/register?next=${encodeURIComponent(next)}` : "/register"}
            className="text-primary underline underline-offset-2"
          >
            Create an account
          </Link>
        </p>
      </div>
      <div className="space-y-2">
        <GoogleButton next={next} />
        <GitHubButton next={next} />
      </div>
      <OrDivider />
      <form
        className="space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy("password");
          setError(null);
          try {
            const result = await signIn("password/login", { email: email.trim(), password });
            router.replace(safeNext(result.next ?? next));
          } catch (err) {
            setError(errorMessage(err));
            setBusy(null);
          }
        }}
      >
        <FormError message={error} />
        <div className="space-y-1.5">
          <Label htmlFor="email">Email</Label>
          <Input
            id="email"
            type="email"
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="h-10"
            required
          />
        </div>
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <Label htmlFor="password">Password</Label>
            <Link
              href={`/forgot-password${email ? `?email=${encodeURIComponent(email.trim())}` : ""}`}
              className="text-xs text-primary hover:underline"
            >
              Forgot password?
            </Link>
          </div>
          <PasswordInput
            id="password"
            autoComplete="current-password"
            value={password}
            onChange={setPassword}
          />
        </div>
        <Button
          type="submit"
          className="h-10 w-full"
          disabled={busy !== null || !email || !password}
        >
          {busy === "password" ? "Signing in…" : "Sign in"}
        </Button>
        <Button
          type="button"
          variant="outline"
          className="h-10 w-full"
          disabled={busy !== null}
          onClick={async () => {
            if (!email.trim()) {
              setError("Enter your email first, and we'll send you a code.");
              return;
            }
            setBusy("code");
            setError(null);
            try {
              await sendEmailCode(email.trim());
              setStep("code");
            } catch (err) {
              setError(errorMessage(err));
            } finally {
              setBusy(null);
            }
          }}
        >
          {busy === "code" ? "Sending…" : "Email code sign-in"}
        </Button>
      </form>
    </div>
  );
}
