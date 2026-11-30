"use client";

import { BellRing, History, Plus, WifiOff, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";

import { AgentThinking, CardButton, FeedList, type FeedHandlers } from "@/components/chat";
import type { FeedEvent, InvoiceView } from "@/components/chat/types";
import { ConfirmDialog, ErrorState, Skeleton, toast } from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { ApiError, errorMessage } from "@/lib/api/errors";
import {
  simulator,
  useChains,
  useInvoiceActions,
  useJobActions,
  useMeta,
  useSessionActions,
  useSessionDetail,
} from "@/lib/api/queries";
import { enablePush, pushEnabled, pushSupported } from "@/lib/notifications/push";
import { useDemoSession } from "@/lib/session/demo-store";
import { openJobs } from "@/lib/session/feed-store";
import { cn } from "@/lib/utils";
import { connectWallet, connectedAddress, payWithWallet, type ChainInfo } from "@/lib/wallets";

import { Composer } from "./composer";
import { CancelJobModal, DisputeModal } from "./modals";
import { useSessionChat } from "./use-session-chat";

type InvoiceLocal = Partial<Pick<InvoiceView, "phase" | "walletAddress">>;
const VERIFY_WINDOW_MS = 60_000;
const PUSH_ASKED = "ab_push_prompt_answered";

/** The live session chat (research 23): the feed, every card's actions, the composer. */
export function SessionChat({ sessionId }: { sessionId: string }) {
  const detail = useSessionDetail(sessionId);
  const closed = detail.data?.phase === "CLOSED";
  const live = detail.isSuccess && !closed;
  const { feed, loaded, error, thinking, status, send, patch } = useSessionChat(sessionId, live);
  const meta = useMeta();
  const chains = useChains();
  const jobs = useJobActions();
  const invoices = useInvoiceActions();
  const session = useSessionActions(sessionId);
  const demo = meta.data?.networkMode === "LOCAL" || meta.data?.networkMode === "DEMO";

  const [local, setLocal] = useState<Record<string, InvoiceLocal>>({});
  const [hidden, setHidden] = useState<Set<number>>(new Set());
  const [inputs, setInputs] = useState<
    Record<string, { busy?: boolean; errors?: Record<string, string> }>
  >({});
  const [dispute, setDispute] = useState<string | null>(null);
  const [cancel, setCancel] = useState<string | null>(null);
  const [ending, setEnding] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  const sessionClosed = closed || feed.events.some((e) => e.kind === "session_closed");
  const chainInfo = (chain: string): ChainInfo | undefined =>
    chains.data?.find((c) => c.chain === chain);
  const setInvoice = (id: string, value: InvoiceLocal) =>
    setLocal((prev) => ({ ...prev, [id]: { ...prev[id], ...value } }));

  // Keep the newest card in view
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [feed.events.length, thinking]);

  // Hand the demo drawer this session's open invoices
  const setDemoInvoices = useDemoSession((s) => s.setInvoices);
  useEffect(() => {
    setDemoInvoices(
      feed.events
        .filter((e): e is Extract<FeedEvent, { kind: "invoice" }> => e.kind === "invoice")
        .map((e) => e.data)
        .filter((d) => d.status === "PENDING" || d.status === "PARTIALLY_PAID")
    );
    return () => setDemoInvoices([]);
  }, [feed.events, setDemoInvoices]);

  const findInvoice = (id: string) =>
    feed.events.find(
      (e): e is Extract<FeedEvent, { kind: "invoice" }> => e.kind === "invoice" && e.data.id === id
    )?.data;

  const run = async (work: () => Promise<unknown>, success?: string) => {
    try {
      await work();
      if (success) toast.success(success);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const verify = async (id: string, txHash?: string) => {
    setInvoice(id, { phase: "verifying" });
    try {
      const result = await invoices.hint(id, txHash);
      if (result.status === "PENDING" && !result.detectedAt) {
        setTimeout(() => {
          setLocal((prev) => {
            if (prev[id]?.phase !== "verifying") return prev;
            toast("Not seen yet: we'll keep watching.");
            return { ...prev, [id]: { ...prev[id], phase: "idle" } };
          });
        }, VERIFY_WINDOW_MS);
      } else {
        setInvoice(id, { phase: "idle" });
      }
    } catch (err) {
      setInvoice(id, { phase: "idle" });
      toast.error(errorMessage(err));
    }
  };

  const handlers: FeedHandlers = {
    demo,
    invoiceView: (invoice) => {
      const mine = local[invoice.id] ?? {};
      const open = invoice.status === "PENDING" || invoice.status === "PARTIALLY_PAID";
      return {
        ...invoice,
        walletAddress: mine.walletAddress ?? connectedAddress(invoice.chain),
        phase: open && mine.phase && mine.phase !== "idle" ? mine.phase : invoice.phase,
      };
    },
    invoice: (id) => ({
      onConnectWallet: () =>
        run(async () => {
          const invoice = findInvoice(id);
          const info = invoice && chainInfo(invoice.chain);
          if (!info) throw new Error("This chain isn't available.");
          const address = await connectWallet(info);
          setInvoice(id, { walletAddress: address });
        }, "Wallet connected"),
      onPay: () =>
        run(async () => {
          const invoice = findInvoice(id);
          const info = invoice && chainInfo(invoice.chain);
          const address = invoice && (local[id]?.walletAddress ?? connectedAddress(invoice.chain));
          if (!info || !address) throw new Error("Connect a wallet first.");
          setInvoice(id, { phase: "wallet_confirm" });
          try {
            const request = await invoices.paymentRequest(id, address);
            const txHash = await payWithWallet(address, request, info);
            setInvoice(id, { phase: "submitted" });
            await invoices.hint(id, txHash);
          } catch (err) {
            setInvoice(id, { phase: "idle" });
            throw err;
          }
        }),
      onVerify: () => void verify(id),
      onSimulate: () =>
        run(async () => {
          const invoice = findInvoice(id);
          if (!invoice?.payTo) throw new Error("No deposit address.");
          const remaining = invoice.received ? sub(invoice.total, invoice.received) : invoice.total;
          await simulator().deposit({
            chain: invoice.chain as "ARC" | "SOLANA" | "STELLAR",
            to_address: invoice.payTo,
            to_ref: invoice.memo ?? "",
            amount: remaining,
          });
          await verify(id);
        }, "Simulated payment sent"),
      onSaveRefundAddress: (address) =>
        run(() => invoices.refundAddress(id, address), "Refund address saved"),
    }),
    job: (jobId) => ({
      onAccept: () => run(() => jobs.accept(jobId), "Accepted · the agent is paid"),
      onDispute: () => setDispute(jobId),
    }),
    onPickChain: (chain) =>
      run(async () => {
        await session.choosePaymentChain(chain);
        const card = [...feed.events].reverse().find((e) => e.kind === "chain_choice");
        if (card) patch(card.seq, { selected: chain });
      }),
    inputState: (requestId) => inputs[requestId] ?? {},
    onSubmitInputs: async (requestId, values) => {
      setInputs((prev) => ({ ...prev, [requestId]: { busy: true } }));
      try {
        await session.answerInput(requestId, values);
        setInputs((prev) => ({ ...prev, [requestId]: {} }));
      } catch (err) {
        const fields = err instanceof ApiError ? (err.fields as Record<string, string>) : undefined;
        setInputs((prev) => ({ ...prev, [requestId]: { errors: fields } }));
        toast.error(errorMessage(err));
      }
    },
    onApprovePayment: () => {
      const event = lastOpen("payment_confirmation");
      if (!event) return;
      void run(async () => {
        await invoices.pay(event.data.invoiceId);
        patch(event.seq, { state: "approved" });
        send("MODAL_RESPONSE", {
          type: "PAYMENT_CONFIRMATION",
          invoice_id: event.data.invoiceId,
          approved: true,
        });
      }, "Payment approved");
    },
    onDeclinePayment: () => {
      const event = lastOpen("payment_confirmation");
      if (!event) return;
      patch(event.seq, { state: "declined" });
      send("MODAL_RESPONSE", {
        type: "PAYMENT_CONFIRMATION",
        invoice_id: event.data.invoiceId,
        approved: false,
      });
    },
    onAnswer: (answer) => {
      const event = [...feed.events]
        .reverse()
        .find((e) => e.kind === "user_prompt" && !e.data.answer);
      if (event) patch(event.seq, { answer });
      send("MODAL_RESPONSE", { type: "USER_PROMPT", value: answer });
    },
    onDraftReview: (jobId) =>
      void run(async () => {
        const draft = await jobs.draftReview(jobId);
        const event = reviewFor(jobId);
        if (event)
          patch(event.seq, { rating: draft.rating, comment: draft.comment, drafted: true });
      }),
    onReview: (jobId, review) =>
      void run(async () => {
        await jobs.review(jobId, { rating: review.rating, comment: review.comment || null });
        const event = reviewFor(jobId);
        if (event) patch(event.seq, { ...review, posted: true, drafted: false });
        send("MODAL_RESPONSE", {
          type: "REVIEW",
          job_id: jobId,
          rating: review.rating,
          comment: review.comment,
          posted: true,
        });
      }, "Review posted"),
    onSkipReview: (seq) => setHidden((prev) => new Set(prev).add(seq)),
  };

  function lastOpen(kind: "payment_confirmation") {
    return [...feed.events]
      .reverse()
      .find(
        (e): e is Extract<FeedEvent, { kind: "payment_confirmation" }> =>
          e.kind === kind && e.data.state === "open"
      );
  }
  function reviewFor(jobId: string) {
    return [...feed.events].reverse().find((e) => e.kind === "review_prompt" && e.jobId === jobId);
  }

  const open = useMemo(() => new Set(openJobs(feed.events)), [feed.events]);
  const inProgress = (jobId: string) =>
    [...feed.events]
      .reverse()
      .find(
        (e) => e.kind === "job_update" && e.jobId === jobId && e.data.status === "IN_PROGRESS"
      ) !== undefined;

  if (error) {
    return error instanceof ApiError && error.status === 404 ? (
      <ErrorState message="This session doesn't exist or isn't yours." />
    ) : (
      <ErrorState message={errorMessage(error)} onRetry={() => location.reload()} />
    );
  }
  if (!loaded) {
    return (
      <div className="space-y-4" aria-busy="true">
        <Skeleton className="ml-auto h-12 w-2/3 rounded-2xl" />
        <Skeleton className="h-32 rounded-2xl" />
      </div>
    );
  }

  return (
    <div className="flex min-h-[calc(100vh-12rem)] flex-col">
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Link
          href="/user-dashboard/sessions/history"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          <History /> History
        </Link>
        <Link
          href="/user-dashboard/sessions?new=1"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          <Plus /> New session
        </Link>
        {!sessionClosed ? (
          <button
            type="button"
            onClick={() => setEnding(true)}
            className={cn(buttonVariants({ variant: "ghost", size: "sm" }), "ml-auto")}
          >
            <X /> End session
          </button>
        ) : null}
      </div>

      {status === "reconnecting" && live ? (
        <p
          role="status"
          className="mb-3 flex items-center gap-2 rounded-lg bg-status-warning/10 px-3 py-2 text-sm text-status-warning"
        >
          <WifiOff className="size-4" /> Reconnecting…
        </p>
      ) : null}

      <div className="flex-1">
        {feed.events.length === 0 && !thinking ? (
          <p className="py-16 text-center text-muted-foreground">
            Say what you need, and your agent gets to work.
          </p>
        ) : null}
        <FeedList
          events={feed.events}
          handlers={handlers}
          hidden={hidden}
          jobAction={(jobId) =>
            open.has(jobId) && !sessionClosed ? (
              <button
                type="button"
                onClick={() => setCancel(jobId)}
                className="rounded-md px-1.5 py-0.5 text-status-danger normal-case hover:bg-status-danger/10"
              >
                Cancel job
              </button>
            ) : null
          }
        />
        {thinking ? (
          <div className="mt-4">
            <AgentThinking />
          </div>
        ) : null}
        <div ref={endRef} />
      </div>

      <PushPrompt events={feed.events} />

      <div className="sticky bottom-0 mt-4 bg-background pt-2 pb-4">
        {sessionClosed ? (
          <p className="rounded-xl border bg-muted/40 px-4 py-3 text-sm">
            This session is closed.{" "}
            <Link
              href="/user-dashboard/sessions?new=1"
              className="font-medium text-primary underline underline-offset-2"
            >
              Start a new one
            </Link>
            .
          </p>
        ) : (
          <Composer
            onSend={(text) => send("USER_MESSAGE", { message: text })}
            thinking={thinking}
            disabled={status === "gone"}
          />
        )}
      </div>

      <DisputeModal
        open={dispute !== null}
        onOpenChange={(o) => !o && setDispute(null)}
        onSubmit={async ({ reason, description, links }) => {
          await jobs.dispute(dispute!, {
            reason,
            description,
            evidence: links.length ? { links } : {},
          });
          toast.success("Dispute opened · under review");
        }}
      />
      <CancelJobModal
        open={cancel !== null}
        onOpenChange={(o) => !o && setCancel(null)}
        inProgress={cancel ? inProgress(cancel) : false}
        onSubmit={async (reason) => {
          await jobs.cancel(cancel!, reason);
          toast.success("Cancel requested");
        }}
      />
      <ConfirmDialog
        open={ending}
        onOpenChange={setEnding}
        title="End this session?"
        description="Your agent cancels any job that isn't delivered yet, then closes the session."
        confirmLabel="End session"
        destructive
        onConfirm={() => send("CANCEL_SESSION")}
      />
    </div>
  );
}

/** "2.51" − "1.00" on decimal strings (6 places, no floats). */
function sub(a: string, b: string): string {
  const scale = (v: string) => {
    const [w, f = ""] = v.split(".");
    return BigInt(w + f.padEnd(6, "0").slice(0, 6));
  };
  const diff = scale(a) - scale(b);
  const text = (diff < BigInt(0) ? BigInt(0) : diff).toString().padStart(7, "0");
  return `${text.slice(0, -6)}.${text.slice(-6)}`.replace(/\.?0+$/, "");
}

/** After the first job starts, offer push once (never on page load). */
function PushPrompt({ events }: { events: FeedEvent[] }) {
  const [show, setShow] = useState(false);
  const started = events.some(
    (e) => e.kind === "job_update" && ["CREATED", "IN_PROGRESS"].includes(e.data.status)
  );
  useEffect(() => {
    if (!started || !pushSupported()) return;
    let asked = false;
    try {
      asked = localStorage.getItem(PUSH_ASKED) === "1";
    } catch {
      asked = true;
    }
    if (asked) return;
    void pushEnabled().then((on) => setShow(!on));
  }, [started]);
  if (!show) return null;
  const done = () => {
    try {
      localStorage.setItem(PUSH_ASKED, "1");
    } catch {
      // storage blocked: the prompt may show again
    }
    setShow(false);
  };
  return (
    <div className="mt-4 flex flex-wrap items-center gap-3 rounded-xl border bg-primary/5 px-4 py-3 text-sm">
      <BellRing className="size-4 text-primary" />
      <span className="flex-1">Get notified when your job is done?</span>
      <CardButton
        onClick={async () => {
          try {
            await enablePush();
            toast.success("Push notifications on");
          } catch (err) {
            toast.error(errorMessage(err));
          }
          done();
        }}
      >
        Turn on
      </CardButton>
      <CardButton variant="ghost" onClick={done}>
        Not now
      </CardButton>
    </div>
  );
}
