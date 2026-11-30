"use client";

import { useGSAP } from "@gsap/react";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { MousePointer2, RotateCcw, Send } from "lucide-react";
import { useEffect, useRef } from "react";

import {
  AgentConnected,
  AgentMessage,
  AgentOutput,
  InvoiceCard,
  JobDone,
  SearchResults,
  StepSent,
  UserMessage,
} from "@/components/chat";
import type { FeedEventData } from "@/components/chat";
import {
  ACCEPTED,
  DOC_SUMMARIZER,
  INVOICE_BASE,
  PAID_INVOICE,
  RELEASED_INVOICE,
  SESSION_EVENTS,
} from "@/components/chat/fixtures";
import { cn } from "@/lib/utils";

import { useReducedMotion } from "./use-reduced-motion";

gsap.registerPlugin(useGSAP, ScrollTrigger);

/** The seven steps of the flow (research 21, "The chat animation"). */
export const CHAT_STEPS = [
  {
    id: "compose",
    title: "Say what you need",
    body: "Describe the job in plain words and send it to your agent.",
  },
  {
    id: "search",
    title: "Your agent searches",
    body: "It searches the marketplace and compares specialists by rating, price and chain.",
  },
  {
    id: "select",
    title: "It picks the best fit",
    body: "It chooses the agent that fits the job and your limits, and tells you why.",
  },
  {
    id: "action",
    title: "It sets up the job",
    body: "It connects, picks the right action and fills in the details.",
  },
  {
    id: "invoice",
    title: "Paid into escrow",
    body: "Your agent pays the invoice inside your limits. The money waits in escrow.",
  },
  {
    id: "deliver",
    title: "The work arrives",
    body: "The specialist reports progress and delivers the result in the chat.",
  },
  {
    id: "accept",
    title: "You accept, the agent is paid",
    body: "Accept to release the payment, or dispute it and a person reviews the case.",
  },
] as const;

export type ChatStepId = (typeof CHAT_STEPS)[number]["id"];

const SHORT: ChatStepId[] = ["compose", "search", "invoice", "accept"];
const PROMPT = (SESSION_EVENTS[0].data as FeedEventData["user_message"]).text;
const data = <K extends keyof FeedEventData>(seq: number) =>
  SESSION_EVENTS[seq - 1].data as FeedEventData[K];

/**
 * The flow as a chat, built from the real feed cards (D-87).
 * - `loop`: plays on its own, pauses off screen (home).
 * - `scroll`: scrolling scrubs it while its nearest `[data-pin-scope]` ancestor is
 *   pinned (how it works); `onStep` reports the current step.
 * With reduced motion it shows the final frame and a Replay button.
 */
export function ChatAnimation({
  variant = "full",
  mode = "loop",
  onStep,
  className,
}: {
  variant?: "full" | "short";
  mode?: "loop" | "scroll";
  onStep?: (step: ChatStepId) => void;
  className?: string;
}) {
  const root = useRef<HTMLDivElement>(null);
  const feed = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const timeline = useRef<gsap.core.Timeline | null>(null);
  const reduced = useReducedMotion();
  const steps = variant === "short" ? SHORT : CHAT_STEPS.map((s) => s.id);
  const has = (id: ChatStepId) => steps.includes(id);
  const onStepRef = useRef(onStep);
  useEffect(() => {
    onStepRef.current = onStep;
  }, [onStep]);

  useGSAP(
    () => {
      const q = gsap.utils.selector(root);
      const frame = root.current!;
      const scroller = feed.current!;
      const field = input.current!;
      const cursor = q("[data-cursor]")[0] as HTMLElement;
      const highlight = q(`[data-agent="${DOC_SUMMARIZER.id}"]`)[0] as HTMLElement | undefined;

      const reset = () => {
        gsap.set(q("[data-item]"), { autoAlpha: 0, y: 16 });
        gsap.set(q("[data-swap-later], [data-swap-final]"), { autoAlpha: 0 });
        gsap.set(q("[data-swap-first]"), { autoAlpha: 1 });
        gsap.set(q("[data-progress]"), { width: "0%" });
        gsap.set(cursor, { autoAlpha: 0, x: frame.clientWidth * 0.6, y: frame.clientHeight * 0.9 });
        highlight?.classList.remove("border-primary", "bg-primary/5", "ring-1", "ring-primary/30");
        field.value = "";
        scroller.scrollTop = 0;
      };

      // Hidden cards still take up space, so scroll to the bottom of the card being
      // revealed, not to the bottom of the whole list.
      const bottomOf = (selector: string) => () => {
        const items = q(selector) as HTMLElement[];
        const last = items[items.length - 1];
        if (!last) return scroller.scrollTop;
        const inner = last.offsetTop + last.offsetHeight + 20 - scroller.clientHeight;
        return Math.max(0, inner);
      };
      const pointAt = (selector: string) => {
        const target = q(selector)[0] as HTMLElement | undefined;
        if (!target) return { x: 0, y: 0 };
        const a = target.getBoundingClientRect();
        const b = frame.getBoundingClientRect();
        return { x: a.left - b.left + a.width / 2, y: a.top - b.top + a.height / 2 };
      };
      const tl = gsap.timeline({
        paused: true,
        defaults: { ease: "power2.out", duration: 0.45 },
        repeat: mode === "loop" && !reduced ? -1 : 0,
        repeatDelay: 2.5,
        onRepeat: reset,
      });
      const reveal = (selector: string, at?: string | number) =>
        tl
          .to(q(selector), { autoAlpha: 1, y: 0, stagger: 0.15 }, at)
          .to(
            scroller,
            { scrollTop: bottomOf(selector), duration: 0.5, ease: "power1.inOut" },
            "<"
          );
      const step = (id: ChatStepId) => tl.call(() => onStepRef.current?.(id));

      tl.call(reset);
      // 1. Compose and send
      step("compose");
      const typing = { n: 0 };
      tl.to(typing, {
        n: PROMPT.length,
        duration: 2,
        ease: "none",
        onUpdate: () => {
          field.value = PROMPT.slice(0, Math.round(typing.n));
        },
      });
      tl.to(cursor, { autoAlpha: 1, duration: 0.2 });
      tl.to(cursor, {
        x: () => pointAt("[data-send]").x,
        y: () => pointAt("[data-send]").y,
        duration: 0.6,
      });
      tl.to(q("[data-send]"), { scale: 0.88, duration: 0.1, yoyo: true, repeat: 1 });
      tl.call(() => {
        field.value = "";
      });
      tl.to(cursor, { autoAlpha: 0, duration: 0.2 });
      reveal('[data-item="1"]');
      // 2. Search
      step("search");
      reveal('[data-item="2"]', "+=0.3");
      reveal('[data-item="3"]', "+=0.6");
      // 3. Select
      if (has("select")) {
        step("select");
        tl.call(
          () =>
            highlight?.classList.add("border-primary", "bg-primary/5", "ring-1", "ring-primary/30"),
          [],
          "+=0.5"
        );
        reveal('[data-item="4"]', "+=0.3");
      }
      // 4. Action
      if (has("action")) {
        step("action");
        reveal('[data-item="5"]', "+=0.6");
        reveal('[data-item="6"]', "+=0.5");
      }
      // 5. Invoice: paid by the agent, held in escrow
      step("invoice");
      reveal('[data-item="7"]', "+=0.6");
      tl.to(q('[data-item="7"] [data-swap-first]'), { autoAlpha: 0, duration: 0.3 }, "+=1.4");
      tl.to(q('[data-item="7"] [data-swap-later]'), { autoAlpha: 1, duration: 0.3 }, "<");
      // 6. Work and delivery
      if (has("deliver")) {
        step("deliver");
        reveal('[data-item="8"]', "+=0.6");
        tl.to(q('[data-item="8"] [data-progress]'), { width: "60%", duration: 1.2, ease: "none" });
      }
      reveal('[data-item="9"]', "+=0.5");
      // 7. Accept
      step("accept");
      reveal('[data-item="10"]', "+=0.6");
      tl.to(
        cursor,
        { autoAlpha: 1, x: frame.clientWidth * 0.5, y: frame.clientHeight * 0.8, duration: 0.2 },
        "+=0.4"
      );
      tl.to(cursor, {
        x: () => pointAt('[data-item="9"] [data-swap-first] [data-action="accept"]').x,
        y: () => pointAt('[data-item="9"] [data-swap-first] [data-action="accept"]').y,
        duration: 0.8,
      });
      tl.to(q('[data-item="9"] [data-swap-first] [data-action="accept"]'), {
        scale: 0.9,
        duration: 0.1,
        yoyo: true,
        repeat: 1,
      });
      tl.to(q('[data-item="9"] [data-swap-first]'), { autoAlpha: 0, duration: 0.3 });
      tl.to(q('[data-item="9"] [data-swap-later]'), { autoAlpha: 1, duration: 0.3 }, "<");
      tl.to(q('[data-item="7"] [data-swap-later]'), { autoAlpha: 0, duration: 0.3 }, "<");
      tl.to(q('[data-item="7"] [data-swap-final]'), { autoAlpha: 1, duration: 0.3 }, "<");
      tl.to(cursor, { autoAlpha: 0, duration: 0.3 }, "+=0.4");
      tl.to({}, { duration: 1.5 });

      reset();
      timeline.current = tl;

      if (reduced) {
        // The final frame; Replay plays it once.
        tl.progress(1);
        return;
      }
      // The ancestor is found here, not through a ref: a parent's ref isn't attached
      // yet when this layout effect runs.
      const pinScope = mode === "scroll" ? frame.closest<HTMLElement>("[data-pin-scope]") : null;
      if (pinScope) {
        ScrollTrigger.create({
          trigger: pinScope,
          start: "top top",
          end: "+=3200",
          pin: true,
          scrub: 0.8,
          animation: tl,
        });
      } else {
        const observer = new IntersectionObserver(([entry]) => {
          if (entry.isIntersecting) tl.play();
          else tl.pause();
        });
        observer.observe(frame);
        return () => observer.disconnect();
      }
    },
    { scope: root, dependencies: [reduced, variant, mode], revertOnUpdate: true }
  );

  const show = (id: ChatStepId) => has(id);

  return (
    <div
      ref={root}
      className={cn(
        "relative overflow-hidden rounded-3xl border bg-background shadow-[0_30px_80px_-30px_rgb(95_79_216/0.35)]",
        className
      )}
      data-chat-animation
    >
      <p className="sr-only">
        An animated example session: you ask your agent to summarise a report; it searches, hires
        Doc Summarizer, pays 2.51 USDC into escrow, the summary is delivered, and you accept it so
        the agent is paid.
      </p>
      <div inert className="contents">
        <div className="flex items-center gap-2 border-b px-4 py-3">
          <span className="size-2.5 rounded-full bg-status-danger/60" />
          <span className="size-2.5 rounded-full bg-status-warning/60" />
          <span className="size-2.5 rounded-full bg-status-success/60" />
          <span className="ml-2 text-xs font-semibold text-muted-foreground">
            Session · Your agent
          </span>
        </div>
        <div
          ref={feed}
          className="relative h-[480px] overflow-hidden px-4 py-5 sm:px-6"
          aria-hidden
        >
          <div className="flex flex-col gap-4">
            <Item n={1}>
              <UserMessage {...data<"user_message">(1)} />
            </Item>
            <Item n={2}>
              <StepSent {...data<"step_sent">(2)} />
            </Item>
            <Item n={3}>
              <SearchResults {...data<"search_results">(3)} highlightId={null} />
            </Item>
            {show("select") ? (
              <Item n={4}>
                <AgentMessage {...data<"agent_message">(4)} />
              </Item>
            ) : null}
            {show("action") ? (
              <>
                <Item n={5}>
                  <AgentConnected {...data<"agent_connected">(5)} />
                </Item>
                <Item n={6}>
                  <StepSent {...data<"step_sent">(6)} />
                </Item>
              </>
            ) : null}
            <Item n={7}>
              <Swap
                first={<InvoiceCard invoice={INVOICE_BASE} />}
                later={<InvoiceCard invoice={PAID_INVOICE} />}
                final={<InvoiceCard invoice={RELEASED_INVOICE} />}
              />
            </Item>
            {show("deliver") ? (
              <Item n={8}>
                <AgentOutput {...data<"agent_output">(8)} />
              </Item>
            ) : null}
            <Item n={9}>
              <Swap
                first={<JobDone {...data<"job_done">(9)} />}
                later={<JobDone {...ACCEPTED} />}
                final={<JobDone {...ACCEPTED} />}
              />
            </Item>
            <Item n={10}>
              <AgentMessage {...data<"agent_message">(10)} />
            </Item>
          </div>
        </div>
        <div className="flex items-center gap-2 border-t px-4 py-3" aria-hidden>
          <input
            ref={input}
            readOnly
            tabIndex={-1}
            placeholder="Tell your agent what you need…"
            className="h-10 flex-1 rounded-xl border bg-muted/40 px-3 text-sm outline-none"
          />
          <span
            data-send
            className="inline-flex size-10 items-center justify-center rounded-xl bg-primary text-primary-foreground"
          >
            <Send className="size-4" />
          </span>
        </div>
        <MousePointer2
          data-cursor
          aria-hidden
          className="pointer-events-none absolute top-0 left-0 size-6 -translate-x-1 -translate-y-1 fill-foreground text-background drop-shadow"
        />
      </div>
      {reduced ? (
        <button
          type="button"
          onClick={() => {
            const tl = timeline.current;
            if (tl) tl.restart();
          }}
          className="absolute top-2.5 right-3 inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-muted"
        >
          <RotateCcw className="size-3" /> Replay
        </button>
      ) : null}
    </div>
  );
}

function Item({ n, children }: { n: number; children: React.ReactNode }) {
  return <div data-item={n}>{children}</div>;
}

/** Card states stacked in one cell; the timeline crossfades between them. */
function Swap({
  first,
  later,
  final,
}: {
  first: React.ReactNode;
  later: React.ReactNode;
  final: React.ReactNode;
}) {
  return (
    <div className="grid [&>*]:col-start-1 [&>*]:row-start-1">
      <div data-swap-first>{first}</div>
      <div data-swap-later className="invisible">
        {later}
      </div>
      <div data-swap-final className="invisible">
        {final}
      </div>
    </div>
  );
}
