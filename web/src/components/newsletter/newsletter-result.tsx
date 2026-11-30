"use client";

import { CheckCircle2, MailX, XCircle } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { Button, buttonVariants } from "@/components/ui/button";
import { api, unwrap } from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";

type State = "working" | "confirmed" | "already" | "invalid" | "ready" | "unsubscribed";

function Panel({
  icon,
  title,
  body,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  body: string;
  children?: React.ReactNode;
}) {
  return (
    <div
      className="mx-auto flex max-w-md flex-col items-center gap-4 py-24 text-center"
      aria-live="polite"
    >
      {icon}
      <h1 className="font-display text-3xl font-bold">{title}</h1>
      <p className="text-muted-foreground">{body}</p>
      {children}
    </div>
  );
}

const home = (
  <Link href="/" className={buttonVariants({ variant: "outline" })}>
    Back to the home page
  </Link>
);

/** `/newsletter/confirm?token=`: confirms on arrival (the link from the confirm email). */
export function ConfirmNewsletter() {
  const token = useSearchParams().get("token") ?? "";
  const [state, setState] = useState<State>(token ? "working" : "invalid");
  const sent = useRef(false);
  useEffect(() => {
    if (!token || sent.current) return;
    sent.current = true;
    unwrap(api.GET("/api/newsletter/confirm", { params: { query: { token } } }))
      .then((r) => setState(r.status))
      .catch(() => setState("invalid"));
  }, [token]);

  if (state === "working") return <Panel icon={null} title="Confirming…" body="One moment." />;
  if (state === "invalid")
    return (
      <Panel
        icon={<XCircle className="size-12 text-status-danger" />}
        title="This link doesn't work"
        body="It may have been used already or copied incompletely. Sign up again from the home page to get a new one."
      >
        {home}
      </Panel>
    );
  return (
    <Panel
      icon={<CheckCircle2 className="size-12 text-status-success" />}
      title={state === "already" ? "You're already subscribed" : "You're subscribed"}
      body="Thanks for confirming. Every email has a one-click unsubscribe link."
    >
      {home}
    </Panel>
  );
}

/** `/newsletter/unsubscribe?token=`: asks first, so link scanners can't unsubscribe anyone. */
export function UnsubscribeNewsletter() {
  const token = useSearchParams().get("token") ?? "";
  const [state, setState] = useState<State>(token ? "ready" : "invalid");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (state === "invalid")
    return (
      <Panel
        icon={<XCircle className="size-12 text-status-danger" />}
        title="This unsubscribe link doesn't work"
        body="Use the link from the bottom of one of our emails."
      >
        {home}
      </Panel>
    );
  if (state === "unsubscribed")
    return (
      <Panel
        icon={<MailX className="size-12 text-muted-foreground" />}
        title="You're unsubscribed"
        body="You won't get the newsletter any more. You can sign up again at any time."
      >
        {home}
      </Panel>
    );
  return (
    <Panel
      icon={<MailX className="size-12 text-muted-foreground" />}
      title="Unsubscribe from the newsletter?"
      body="You'll stop getting product news from Agentic Bay."
    >
      <Button
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setError(null);
          try {
            await unwrap(api.POST("/api/newsletter/unsubscribe", { body: { token } }));
            setState("unsubscribed");
          } catch (err) {
            setError(errorMessage(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "Unsubscribing…" : "Unsubscribe"}
      </Button>
      {error ? (
        <p role="alert" className="text-sm text-status-danger">
          {error}
        </p>
      ) : null}
    </Panel>
  );
}
