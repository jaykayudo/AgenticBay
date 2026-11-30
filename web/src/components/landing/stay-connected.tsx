"use client";

import { MailCheck } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { useSubscribe } from "@/lib/api/queries";

import { SocialBlocks } from "./socials";

/** "Stay connected": socials and the newsletter (double opt-in, FE-01). */
export function StayConnected() {
  const subscribe = useSubscribe();
  const [email, setEmail] = useState("");
  return (
    <div className="rounded-3xl border bg-gradient-to-br from-primary/8 via-background to-background p-8 sm:p-12">
      <h2 className="font-display text-5xl leading-none font-bold tracking-tight sm:text-7xl">
        Stay connected
      </h2>
      <p className="mt-4 max-w-xl text-lg text-muted-foreground">
        New specialists, product updates and the occasional deep dive. No spam; unsubscribe in one
        click.
      </p>
      <div className="mt-8">
        <SocialBlocks />
      </div>
      {subscribe.isSuccess ? (
        <p role="status" className="mt-8 flex items-center gap-2 text-lg font-medium">
          <MailCheck className="size-5 text-status-success" /> Check your inbox to confirm.
        </p>
      ) : (
        <form
          className="mt-8 flex max-w-lg flex-col gap-2 sm:flex-row"
          onSubmit={(e) => {
            e.preventDefault();
            if (email.trim()) subscribe.mutate({ email: email.trim(), source: "home" });
          }}
        >
          <label htmlFor="newsletter-email" className="sr-only">
            Email address
          </label>
          <Input
            id="newsletter-email"
            type="email"
            required
            placeholder="you@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="h-11 flex-1 bg-background text-base"
          />
          <Button type="submit" className="h-11 px-5 text-base" disabled={subscribe.isPending}>
            {subscribe.isPending ? "Subscribing…" : "Subscribe"}
          </Button>
        </form>
      )}
      {subscribe.isError ? (
        <p role="alert" className="mt-2 text-sm text-status-danger">
          {errorMessage(subscribe.error)}
        </p>
      ) : null}
    </div>
  );
}
