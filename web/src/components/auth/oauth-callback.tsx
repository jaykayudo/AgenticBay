"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";

import { toast } from "@/components/kit";
import { LogoMark } from "@/components/shell/logo";
import { errorMessage } from "@/lib/api/errors";
import { SOCIAL_LABELS, type SocialProvider, safeNext, signIn } from "@/lib/auth/flows";
import { ensureSession } from "@/lib/auth/session";

/** The provider returns here with ?code&state: finish sign-in or linking, then continue. */
function Callback({ provider }: { provider: SocialProvider }) {
  const params = useSearchParams();
  const router = useRouter();
  const started = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const label = SOCIAL_LABELS[provider];

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const code = params.get("code");
    const state = params.get("state");
    const denied = params.get("error");
    if (denied || !code || !state) {
      setError(
        denied === "access_denied"
          ? `${label} sign-in was cancelled.`
          : `${label} didn't finish signing you in.`
      );
      return;
    }
    (async () => {
      // Linking needs the current session's token, which a full reload dropped.
      await ensureSession();
      try {
        const result = await signIn(`${provider}/callback`, { code, state });
        if (result.intent === "link") {
          toast.success(`${label} account connected`);
          router.replace(safeNext(result.next ?? "/profile"));
        } else {
          router.replace(safeNext(result.next));
        }
      } catch (err) {
        setError(errorMessage(err));
      }
    })();
  }, [params, router, provider, label]);

  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 px-4 text-center">
      <LogoMark className="size-10" />
      {error ? (
        <>
          <p role="alert" className="max-w-sm">
            {error}
          </p>
          <Link href="/login" className="text-sm text-primary hover:underline">
            Back to sign in
          </Link>
        </>
      ) : (
        <p className="text-muted-foreground" aria-live="polite">
          Signing you in…
        </p>
      )}
    </div>
  );
}

export function OAuthCallback({ provider }: { provider: SocialProvider }) {
  return (
    <Suspense>
      <Callback provider={provider} />
    </Suspense>
  );
}
