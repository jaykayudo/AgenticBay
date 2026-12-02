import type { FeedEvent } from "@/components/chat/types";

/** The chat's events in seq order, with invoice and form cards updated in place. */
export type FeedState = { events: FeedEvent[]; lastSeq: number };

export const EMPTY_FEED: FeedState = { events: [], lastSeq: 0 };

/** The card a later event updates instead of adding a new one (by invoice or form id). */
function cardKey(event: FeedEvent): string | null {
  if (event.kind === "invoice") return `invoice:${event.data.id}`;
  if (event.kind === "input_required") return `form:${event.data.requestId}`;
  return null;
}

/**
 * Merge events from the feed endpoint or the socket:
 * - duplicates (same seq) are dropped, except an invoice or form update, which
 *   replaces the data of the card already shown (it keeps its place);
 * - everything else is inserted in seq order.
 */
export function mergeFeed(state: FeedState, incoming: FeedEvent[], lastSeq?: number): FeedState {
  if (!incoming.length && (lastSeq ?? 0) <= state.lastSeq) return state;
  const events = state.events.slice();
  const seqs = new Set(events.map((e) => e.seq));
  const cards = new Map<string, number>();
  events.forEach((e, i) => {
    const key = cardKey(e);
    if (key && !cards.has(key)) cards.set(key, i);
  });
  for (const event of incoming) {
    const key = cardKey(event);
    if (key && cards.has(key)) {
      const index = cards.get(key)!;
      events[index] = { ...events[index], data: event.data } as FeedEvent;
      continue;
    }
    if (seqs.has(event.seq)) continue;
    seqs.add(event.seq);
    let at = events.length;
    while (at > 0 && events[at - 1].seq > event.seq) at -= 1;
    events.splice(at, 0, event);
    if (key) {
      // indexes after the insertion point moved by one
      for (const [k, i] of cards) if (i >= at) cards.set(k, i + 1);
      cards.set(key, at);
    }
  }
  for (const event of incoming) followOn(events, event);
  const maxSeq = Math.max(state.lastSeq, lastSeq ?? 0, ...incoming.map((e) => e.seq));
  return { events, lastSeq: maxSeq };
}

const ACCEPTED = new Set(["ACCEPTED", "SETTLED"]);
const DISPUTED = new Set(["DISPUTED", "RESOLVED"]);

/**
 * Cards whose state is decided later (on read the server fills it in): an answered
 * form, and a delivery that was accepted or disputed. Applied as events arrive live.
 */
function followOn(events: FeedEvent[], event: FeedEvent): void {
  if (event.kind === "inputs_provided") {
    const i = events.findIndex(
      (e) => e.kind === "input_required" && e.data.requestId === event.data.requestId
    );
    if (i >= 0 && events[i].kind === "input_required") {
      events[i] = { ...events[i], data: { ...events[i].data, status: "ANSWERED" } } as FeedEvent;
    }
  }
  if (event.kind === "job_update" && event.jobId) {
    const state = ACCEPTED.has(event.data.status)
      ? "accepted"
      : DISPUTED.has(event.data.status)
        ? "disputed"
        : null;
    if (!state) return;
    events.forEach((e, i) => {
      if (e.kind === "job_done" && e.jobId === event.jobId && e.data.state !== state) {
        events[i] = { ...e, data: { ...e.data, state } } as FeedEvent;
      }
    });
  }
}

/** The newest open job's id (for the cancel strip), from job_update/invoice events. */
export function openJobs(events: FeedEvent[]): string[] {
  const latest = new Map<string, string>();
  for (const e of events) {
    if (e.kind === "job_update" && e.jobId) latest.set(e.jobId, e.data.status);
    if (e.kind === "job_done" && e.jobId) latest.set(e.jobId, "DELIVERED");
  }
  return [...latest]
    .filter(([, s]) => ["CREATED", "AWAITING_PAYMENT", "IN_PROGRESS"].includes(s))
    .map(([id]) => id);
}
