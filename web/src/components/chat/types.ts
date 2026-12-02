/**
 * The session feed's display events (FE-05), from the backend's OpenAPI schema
 * (`app/sessions/feed_models.py`). Phase 13's fixtures and Phase 14's live feed
 * both use these, so the cards can't drift from what the backend sends.
 */
import type { components } from "@/lib/api/schema";

type S = components["schemas"];

export type FeedEvent = S["FeedPage"]["items"][number];
export type FeedKind = FeedEvent["kind"];
export type Side = FeedEvent["side"];

export type FeedEventOf<K extends FeedKind> = Extract<FeedEvent, { kind: K }>;
export type FeedEventData = { [K in FeedKind]: FeedEventOf<K>["data"] } & {
  agent_thinking: Record<string, never>;
};

export type PriceRange = S["FeedPriceRange"];
export type AgentSummary = S["AgentSummary"];
export type ConnectedAgent = S["ConnectedAgent"];
export type ActionSummary = S["ActionSummary"];
export type FormValue = S["FormValue"];
export type SpendLine = S["SpendLine"];
export type InvoiceData = S["InvoiceData"];
export type InvoiceStatus = InvoiceData["status"];
export type InvoicePhase = NonNullable<InvoiceData["phase"]>;

/** The invoice card's data plus what only the browser knows (the connected wallet). */
export type InvoiceView = InvoiceData & { walletAddress?: string | null };
