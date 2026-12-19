"use client";

import { SiGithub } from "@icons-pack/react-simple-icons";
import { Eye, EyeOff } from "lucide-react";
import { useState } from "react";

import { CodeInput, useResendTimer } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { useSignInProviders } from "@/lib/api/queries";
import {
  PASSWORD_MIN,
  SOCIAL_LABELS,
  type SocialProvider,
  passwordStrength,
  startSocial,
} from "@/lib/auth/flows";
import { cn } from "@/lib/utils";

/** The Google and GitHub buttons the backend has credentials for, then "or"; else nothing. */
export function SocialSignIn({ next }: { next?: string | null }) {
  const providers = useSignInProviders();
  if (providers.length === 0) return null;
  return (
    <>
      <div className="space-y-2">
        {providers.map((provider) => (
          <SocialButton key={provider} provider={provider} next={next} />
        ))}
      </div>
      <OrDivider />
    </>
  );
}

function SocialButton({ provider, next }: { provider: SocialProvider; next?: string | null }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="space-y-2">
      <Button
        type="button"
        variant="outline"
        className="h-10 w-full text-sm"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setError(null);
          try {
            await startSocial(provider, "signin", next);
          } catch (err) {
            setError(errorMessage(err));
            setBusy(false);
          }
        }}
      >
        {provider === "github" ? <SiGithub aria-hidden className="size-4" /> : <GoogleIcon />}
        {`Continue with ${SOCIAL_LABELS[provider]}`}
      </Button>
      {error ? <p className="text-sm text-status-danger">{error}</p> : null}
    </div>
  );
}

function GoogleIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden className="size-4">
      <path
        fill="#4285F4"
        d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.5a5.6 5.6 0 0 1-2.4 3.6v3h3.9c2.2-2.1 3.5-5.1 3.5-8.8z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.2 0 6-1.1 8-2.9l-3.9-3c-1.1.7-2.5 1.2-4.1 1.2-3.1 0-5.8-2.1-6.7-5H1.3v3.1A12 12 0 0 0 12 24z"
      />
      <path fill="#FBBC05" d="M5.3 14.3a7.2 7.2 0 0 1 0-4.6V6.6H1.3a12 12 0 0 0 0 10.8l4-3.1z" />
      <path
        fill="#EA4335"
        d="M12 4.8c1.8 0 3.3.6 4.6 1.8l3.4-3.4A12 12 0 0 0 1.3 6.6l4 3.1c.9-2.9 3.6-4.9 6.7-4.9z"
      />
    </svg>
  );
}

function OrDivider() {
  return (
    <div className="flex items-center gap-3 text-xs text-muted-foreground">
      <span className="h-px flex-1 bg-border" />
      or
      <span className="h-px flex-1 bg-border" />
    </div>
  );
}

export function PasswordInput({
  id,
  value,
  onChange,
  autoComplete,
  invalid,
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  autoComplete: string;
  invalid?: boolean;
}) {
  const [shown, setShown] = useState(false);
  return (
    <div className="relative">
      <Input
        id={id}
        type={shown ? "text" : "password"}
        value={value}
        autoComplete={autoComplete}
        aria-invalid={invalid || undefined}
        onChange={(e) => onChange(e.target.value)}
        className="h-10 pr-10"
        required
      />
      <button
        type="button"
        aria-label={shown ? "Hide password" : "Show password"}
        onClick={() => setShown((v) => !v)}
        className="absolute inset-y-0 right-0 inline-flex w-10 items-center justify-center text-muted-foreground"
      >
        {shown ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
      </button>
    </div>
  );
}

const STRENGTH = ["Too short", "Fair", "Good", "Strong", "Very strong"];

export function StrengthMeter({ password }: { password: string }) {
  const score = passwordStrength(password);
  return (
    <div className="space-y-1.5">
      <div className="flex gap-1" aria-hidden>
        {[1, 2, 3, 4].map((step) => (
          <span
            key={step}
            className={cn(
              "h-1 flex-1 rounded-full bg-muted",
              score >= step && (score <= 1 ? "bg-status-warning" : "bg-status-success")
            )}
          />
        ))}
      </div>
      <p className="text-xs text-muted-foreground" aria-live="polite">
        {password ? `${STRENGTH[score]} · ` : ""}At least {PASSWORD_MIN} characters, not your email,
        and not a known leaked password.
      </p>
    </div>
  );
}

/** The six-box code step with a 60 s resend timer. */
export function CodeStep({
  email,
  onSubmit,
  onResend,
  onBack,
  title = "Check your email",
}: {
  email: string;
  onSubmit: (code: string) => Promise<void>;
  onResend: () => Promise<unknown>;
  onBack: () => void;
  title?: string;
}) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const timer = useResendTimer(60);

  const submit = async (value: string) => {
    setBusy(true);
    setError(null);
    try {
      await onSubmit(value);
    } catch (err) {
      setError(errorMessage(err));
      setCode("");
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-display text-3xl font-semibold">{title}</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          We sent a 6-digit code to <span className="font-medium text-foreground">{email}</span>.
        </p>
      </div>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (code.length === 6) void submit(code);
        }}
      >
        <CodeInput
          value={code}
          onChange={setCode}
          onComplete={submit}
          disabled={busy}
          invalid={!!error}
          autoFocus
        />
        {error ? (
          <p role="alert" className="text-sm text-status-danger">
            {error}
          </p>
        ) : null}
        {notice ? <p className="text-sm text-muted-foreground">{notice}</p> : null}
        <Button type="submit" className="h-10 w-full" disabled={busy || code.length !== 6}>
          {busy ? "Checking…" : "Verify"}
        </Button>
      </form>
      <div className="flex items-center justify-between text-sm">
        <button
          type="button"
          disabled={!timer.ready}
          onClick={async () => {
            setError(null);
            try {
              await onResend();
              setNotice("A new code is on its way.");
              timer.restart();
            } catch (err) {
              setError(errorMessage(err));
            }
          }}
          className="text-primary hover:underline disabled:text-muted-foreground disabled:no-underline"
        >
          {timer.ready ? "Resend code" : `Resend in ${timer.left}s`}
        </button>
        <button
          type="button"
          onClick={onBack}
          className="text-muted-foreground hover:text-foreground"
        >
          Use a different email
        </button>
      </div>
    </div>
  );
}

export function FormError({ message }: { message: React.ReactNode | null }) {
  return message ? (
    <div
      role="alert"
      className="rounded-lg border border-status-danger/30 bg-status-danger/5 px-3 py-2 text-sm"
    >
      {message}
    </div>
  ) : null;
}
