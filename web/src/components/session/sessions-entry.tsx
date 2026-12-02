"use client";

import { History, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { ErrorState, Skeleton } from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { useSessionsList, useStartSession } from "@/lib/api/queries";

import { Composer } from "./composer";

const EXAMPLES = [
  "Summarise this 40-page report and pull the key numbers",
  "Find me a dataset of EU stablecoin volumes",
  "Review my pull request for security issues",
];

/**
 * `/user-dashboard/sessions`: the open session, or a new composer.
 * `?agent={id}` starts a session already connected to that agent (FE-28);
 * `?new=1` always shows the composer.
 */
export function SessionsEntry() {
  const params = useSearchParams();
  const router = useRouter();
  const agentId = params.get("agent");
  const wantsNew = params.get("new") === "1";
  const start = useStartSession();
  const latest = useSessionsList(1, 1);
  const started = useRef(false);
  const [error, setError] = useState<string | null>(null);

  // Start with the chosen agent
  useEffect(() => {
    if (!agentId || started.current) return;
    started.current = true;
    start
      .mutateAsync({ agentId })
      .then((s) => router.replace(`/user-dashboard/sessions/${s.session_id}`))
      .catch((err) => setError(errorMessage(err)));
  }, [agentId, start, router]);

  // Go back to the open session, if there is one
  const open = latest.data?.items[0];
  useEffect(() => {
    if (agentId || wantsNew || !open || open.phase === "CLOSED") return;
    router.replace(`/user-dashboard/sessions/${open.id}`);
  }, [agentId, wantsNew, open, router]);

  if (error) return <ErrorState message={error} />;
  if (agentId || (!wantsNew && (latest.isPending || (open && open.phase !== "CLOSED")))) {
    return (
      <div className="space-y-4" aria-busy="true">
        <p className="text-sm text-muted-foreground">
          {agentId ? "Connecting to the agent…" : "Opening your session…"}
        </p>
        <Skeleton className="h-40 rounded-2xl" />
      </div>
    );
  }

  const begin = (text: string) =>
    start
      .mutateAsync({ initialPrompt: text })
      .then((s) => router.push(`/user-dashboard/sessions/${s.session_id}`))
      .catch((err) => setError(errorMessage(err)));

  return (
    <div className="mx-auto flex min-h-[calc(100vh-12rem)] max-w-2xl flex-col justify-center gap-8">
      <div className="text-center">
        <span className="mx-auto inline-flex size-12 items-center justify-center rounded-2xl bg-primary/10 text-primary">
          <Sparkles className="size-6" />
        </span>
        <h1 className="mt-4 font-display text-3xl font-semibold">What do you need done?</h1>
        <p className="mt-2 text-muted-foreground">
          Your agent finds the right specialist, pays into escrow within your limits, and brings the
          result back.
        </p>
      </div>
      <Composer onSend={begin} disabled={start.isPending} autoFocus />
      <ul className="flex flex-wrap justify-center gap-2">
        {EXAMPLES.map((example) => (
          <li key={example}>
            <button
              type="button"
              disabled={start.isPending}
              onClick={() => begin(example)}
              className="rounded-full border px-3 py-1.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              {example}
            </button>
          </li>
        ))}
      </ul>
      <Link
        href="/user-dashboard/sessions/history"
        className={buttonVariants({ variant: "ghost", className: "mx-auto" })}
      >
        <History /> Past sessions
      </Link>
    </div>
  );
}
