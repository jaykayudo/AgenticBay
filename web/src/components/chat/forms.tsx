"use client";

import { Lock, MessageCircleQuestion, ShieldCheck, Star } from "lucide-react";
import { useState } from "react";

import { type JsonSchema, JsonSchemaForm, type JsonValue } from "@/components/kit";
import { cn } from "@/lib/utils";

import { CardButton, SystemCard } from "./parts";
import type { FeedEventData } from "./types";

/** A service agent asks for details mid-job (FE-06); answered with the schema form. */
export function InputRequired({
  message,
  schema,
  prefilled,
  filledByAgent,
  status = "OPEN",
  onSubmit,
  busy,
  errors,
}: FeedEventData["input_required"] & {
  onSubmit?: (values: JsonValue) => void;
  busy?: boolean;
  errors?: Record<string, string>;
}) {
  if (status !== "OPEN") {
    return (
      <SystemCard data-card="input-required" data-status={status}>
        <p className="text-muted-foreground">
          {status === "ANSWERED"
            ? "Details sent to the agent."
            : "This form is no longer needed: the job ended."}
        </p>
      </SystemCard>
    );
  }
  return (
    <SystemCard
      title="The agent needs a few details"
      data-card="input-required"
      data-status={status}
    >
      <p className="mb-3 text-muted-foreground">{message}</p>
      <JsonSchemaForm
        key={JSON.stringify(prefilled ?? {})}
        schema={schema as JsonSchema}
        initial={prefilled as JsonValue | undefined}
        locked={filledByAgent ?? []}
        submitLabel={busy ? "Sending…" : "Send"}
        disabled={busy}
        serverErrors={errors}
        onSubmit={(v) => onSubmit?.(v)}
      />
    </SystemCard>
  );
}

/** What was sent back, read-only; secrets stay masked. */
export function InputsProvided({ values }: FeedEventData["inputs_provided"]) {
  return (
    <div className="ml-auto max-w-[85%] text-right">
      <p className="mb-1 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
        Your agent sent
      </p>
      <dl className="inline-grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 rounded-xl border bg-muted/40 px-3 py-2 text-left text-sm">
        {values.map((v) => (
          <div key={v.label} className="contents">
            <dt className="text-muted-foreground">{v.label}</dt>
            <dd className="flex items-center gap-1 font-medium">
              {v.secret ? "••••••" : v.value}
              {v.byAgent ? (
                <Lock aria-label="Filled by your agent" className="size-3 text-muted-foreground" />
              ) : null}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/** A payment above the confirm-above limit waits for the user. */
export function PaymentConfirmation({
  amount,
  token,
  reason,
  state = "open",
  onApprove,
  onDecline,
}: FeedEventData["payment_confirmation"] & { onApprove?: () => void; onDecline?: () => void }) {
  return (
    <SystemCard
      title="Approve this payment?"
      icon={<ShieldCheck className="size-4" />}
      className="border-status-warning/40"
      data-card="payment-confirmation"
    >
      <p>
        {amount} {token} needs your approval{reason ? `: ${reason}` : "."}
      </p>
      {state === "open" ? (
        <div className="mt-3 flex gap-2">
          <CardButton onClick={onApprove}>Approve</CardButton>
          <CardButton variant="secondary" onClick={onDecline}>
            Decline
          </CardButton>
        </div>
      ) : (
        <p className="mt-2 text-sm text-muted-foreground">
          {state === "approved" ? "Approved" : "Declined"}
        </p>
      )}
    </SystemCard>
  );
}

/** A question from the user agent: choices or free text. */
export function UserPrompt({
  question,
  choices,
  answer,
  onAnswer,
}: FeedEventData["user_prompt"] & { onAnswer?: (answer: string) => void }) {
  const [text, setText] = useState("");
  return (
    <SystemCard
      title={question}
      icon={<MessageCircleQuestion className="size-4" />}
      data-card="user-prompt"
    >
      {answer ? (
        <p className="text-muted-foreground">You answered: {answer}</p>
      ) : choices?.length ? (
        <div className="flex flex-wrap gap-2">
          {choices.map((choice) => (
            <CardButton key={choice} variant="secondary" onClick={() => onAnswer?.(choice)}>
              {choice}
            </CardButton>
          ))}
        </div>
      ) : (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (text.trim()) onAnswer?.(text.trim());
          }}
        >
          <input
            aria-label="Your answer"
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="h-8 flex-1 rounded-lg border bg-background px-2.5 text-sm"
          />
          <CardButton type="submit">Send</CardButton>
        </form>
      )}
    </SystemCard>
  );
}

/** Rate the job after acceptance; the agent can draft it (D-72). */
export function ReviewPrompt({
  rating: initialRating = 0,
  comment: initialComment = "",
  drafted,
  posted,
  onSubmit,
  onDraft,
  onSkip,
}: FeedEventData["review_prompt"] & {
  onSubmit?: (review: { rating: number; comment: string }) => void;
  onDraft?: () => void;
  onSkip?: () => void;
}) {
  const [rating, setRating] = useState<number>(initialRating ?? 0);
  const [comment, setComment] = useState<string>(initialComment ?? "");
  return (
    <SystemCard
      title={posted ? "Your review" : "How did it go?"}
      icon={<Star className="size-4" />}
      data-card="review-prompt"
    >
      <div className="flex gap-1" role="radiogroup" aria-label="Rating">
        {[1, 2, 3, 4, 5].map((n) => (
          <button
            key={n}
            type="button"
            role="radio"
            aria-checked={rating === n}
            aria-label={`${n} star${n > 1 ? "s" : ""}`}
            disabled={posted}
            onClick={() => setRating(n)}
          >
            <Star
              className={cn(
                "size-5",
                n <= rating ? "fill-amber-400 text-amber-400" : "text-muted-foreground"
              )}
            />
          </button>
        ))}
      </div>
      {posted ? (
        comment ? (
          <p className="mt-2">{comment}</p>
        ) : null
      ) : (
        <>
          <textarea
            aria-label="Comment"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            rows={3}
            className="mt-2 w-full rounded-lg border bg-background px-2.5 py-1.5 text-sm"
          />
          {drafted ? (
            <p className="text-xs text-muted-foreground">
              Drafted by your agent: edit before posting.
            </p>
          ) : null}
          <div className="mt-2 flex gap-2">
            <CardButton disabled={!rating} onClick={() => onSubmit?.({ rating, comment })}>
              Post review
            </CardButton>
            <CardButton variant="ghost" onClick={onDraft}>
              Let my agent write it
            </CardButton>
            {onSkip ? (
              <CardButton variant="ghost" onClick={onSkip}>
                Skip
              </CardButton>
            ) : null}
          </div>
        </>
      )}
    </SystemCard>
  );
}
