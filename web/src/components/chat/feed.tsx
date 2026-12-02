"use client";

import {
  AgentConnected,
  AgentOutput,
  ChainChoice,
  PrincipalReleased,
  SearchResults,
} from "./agents";
import {
  AgentMessage,
  ErrorLine,
  JobUpdate,
  SessionClosed,
  SessionRedirect,
  StepSent,
  UserMessage,
} from "./bubbles";
import {
  InputRequired,
  InputsProvided,
  PaymentConfirmation,
  ReviewPrompt,
  UserPrompt,
} from "./forms";
import { type InvoiceActions, InvoiceCard } from "./invoice-card";
import { type JobDoneActions, JobDone } from "./job-done";
import { JobHeader } from "./parts";
import type { FeedEvent, InvoiceView } from "./types";

/** Every callback a live feed can wire (Phase 14); fixtures pass none. */
export type FeedHandlers = {
  invoice?: (invoiceId: string) => InvoiceActions;
  /** The browser's own state on top of the backend's (wallet, paying, verifying). */
  invoiceView?: (invoice: InvoiceView) => InvoiceView;
  job?: (jobId: string) => JobDoneActions;
  onPickChain?: (chain: string) => void;
  onSubmitInputs?: (requestId: string, values: Record<string, unknown>) => void;
  inputState?: (requestId: string) => { busy?: boolean; errors?: Record<string, string> };
  onApprovePayment?: () => void;
  onDeclinePayment?: () => void;
  onAnswer?: (answer: string) => void;
  onReview?: (jobId: string, review: { rating: number; comment: string }) => void;
  onDraftReview?: (jobId: string) => void;
  onSkipReview?: (seq: number) => void;
  demo?: boolean;
};

/** One feed event as its card. */
export function FeedEventView({
  event,
  handlers = {},
}: {
  event: FeedEvent;
  handlers?: FeedHandlers;
}) {
  switch (event.kind) {
    case "user_message":
      return <UserMessage {...event.data} />;
    case "agent_message":
      return <AgentMessage {...event.data} />;
    case "step_sent":
      return <StepSent {...event.data} />;
    case "search_results":
      return <SearchResults {...event.data} />;
    case "agent_connected":
      return <AgentConnected {...event.data} />;
    case "chain_choice":
      return <ChainChoice {...event.data} onPick={handlers.onPickChain} />;
    case "agent_output":
      return <AgentOutput {...event.data} />;
    case "input_required":
      return (
        <InputRequired
          {...event.data}
          {...handlers.inputState?.(event.data.requestId)}
          onSubmit={(values) => handlers.onSubmitInputs?.(event.data.requestId, values)}
        />
      );
    case "inputs_provided":
      return <InputsProvided {...event.data} />;
    case "invoice":
      return (
        <InvoiceCard
          invoice={handlers.invoiceView?.(event.data) ?? event.data}
          actions={handlers.invoice?.(event.data.id)}
          demo={handlers.demo}
        />
      );
    case "payment_confirmation":
      return (
        <PaymentConfirmation
          {...event.data}
          onApprove={handlers.onApprovePayment}
          onDecline={handlers.onDeclinePayment}
        />
      );
    case "principal_released":
      return <PrincipalReleased {...event.data} />;
    case "job_update":
      return <JobUpdate {...event.data} />;
    case "job_done":
      return (
        <JobDone {...event.data} actions={event.jobId ? handlers.job?.(event.jobId) : undefined} />
      );
    case "review_prompt":
      return (
        <ReviewPrompt
          // a draft from the agent arrives as new props: start the form over with it
          key={`${event.seq}-${event.data.drafted ? "drafted" : ""}-${event.data.rating ?? ""}`}
          {...event.data}
          onSubmit={(r) => event.jobId && handlers.onReview?.(event.jobId, r)}
          onDraft={() => event.jobId && handlers.onDraftReview?.(event.jobId)}
          onSkip={() => handlers.onSkipReview?.(event.seq)}
        />
      );
    case "user_prompt":
      return <UserPrompt {...event.data} onAnswer={handlers.onAnswer} />;
    case "session_redirect":
      return <SessionRedirect {...event.data} />;
    case "error":
      return <ErrorLine {...event.data} />;
    case "session_closed":
      return <SessionClosed {...event.data} />;
  }
}

/** The feed: events in order, a thin header where a new job's cards start. */
export function FeedList({
  events,
  handlers,
  className,
  jobAction,
  hidden,
}: {
  events: FeedEvent[];
  handlers?: FeedHandlers;
  className?: string;
  /** Rendered beside a job's header (e.g. "Cancel job" while it's open). */
  jobAction?: (jobId: string) => React.ReactNode;
  /** Seqs not to show (a skipped review prompt). */
  hidden?: Set<number>;
}) {
  let lastJob: string | null | undefined;
  return (
    <ol className={className ?? "flex flex-col gap-4"} aria-label="Conversation">
      {events.map((event) => {
        if (hidden?.has(event.seq)) return null;
        const header = event.jobId && event.jobId !== lastJob ? (event.jobLabel ?? "Job") : null;
        if (event.jobId) lastJob = event.jobId;
        return (
          <li
            key={event.seq}
            data-seq={event.seq}
            data-kind={event.kind}
            className="flex flex-col gap-4"
          >
            {header ? (
              <JobHeader label={header} action={event.jobId ? jobAction?.(event.jobId) : null} />
            ) : null}
            <FeedEventView event={event} handlers={handlers} />
          </li>
        );
      })}
    </ol>
  );
}
