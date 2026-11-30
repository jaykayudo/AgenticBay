/**
 * The session feed's display events (research 23, FE-05). Phase 13 renders them
 * from fixtures; Phase 14 feeds the same shapes from `GET /api/sessions/{id}/feed`
 * and the `FEED_EVENT` socket messages.
 */
import type { JsonSchema } from "@/components/kit";

export type Side = "user" | "agent" | "system";

export type PriceRange = { min: string | null; max: string | null; token: string; quoted: boolean };

export type AgentSummary = {
  id: string;
  name: string;
  avatarUrl?: string | null;
  tier?: string | null;
  rating?: string | null;
  reviewCount?: number;
  priceRange?: PriceRange | null;
  chains: string[];
  reason?: string;
};

export type ActionSummary = {
  name: string;
  description: string;
  /** A FIXED amount, or null when the agent quotes per job. */
  price: string | null;
  token?: string;
  /** "Takes up to X USDC of your money for {purpose}" (funded actions). */
  funding?: { maxPrincipal: string; purpose: string } | null;
};

export type InvoiceStatus =
  | "PENDING"
  | "PARTIALLY_PAID"
  | "PAID"
  | "RELEASING"
  | "DISBURSED"
  | "EXPIRED"
  | "CANCELLED"
  | "REFUNDING"
  | "REFUNDED"
  | "REFUND_HELD"
  | "REFUND_UNCLAIMED";

/** Client-side progress the card shows on top of the backend status. */
export type InvoicePhase =
  | "idle"
  | "paying_with_agent"
  | "awaiting_approval"
  | "wallet_confirm"
  | "submitted"
  | "verifying"
  | "seen";

export type InvoiceData = {
  id: string;
  status: InvoiceStatus;
  chain: string;
  token: string;
  serviceFee: string;
  principal?: string | null;
  networkFee: string;
  total: string;
  received?: string | null;
  payTo?: string | null;
  memo?: string | null;
  expiresAt?: string | null;
  refundAddress?: string | null;
  refundTxHash?: string | null;
  explorerTx?: string | null;
  /** Who pays: the user (wallet or transfer) or the user agent (pay_invoice). */
  payer: "user" | "agent";
  phase?: InvoicePhase;
  walletAddress?: string | null;
  replacedBy?: string | null;
};

export type SpendLine = { description: string; amount: string; link?: string | null };

export type FormValue = { label: string; value: string; secret?: boolean; byAgent?: boolean };

export type FeedEventData = {
  user_message: { text: string };
  agent_message: { text: string; level?: "info" | "warning" | "error" };
  agent_thinking: Record<string, never>;
  step_sent: {
    step: "search" | "connect" | "service" | "accept" | "cancel" | "dispute" | "close";
    label: string;
    arguments?: FormValue[];
  };
  search_results: { query: string; results: AgentSummary[]; highlightId?: string | null };
  agent_connected: {
    agent: AgentSummary & { description: string };
    actions: ActionSummary[];
    selectedAction?: string | null;
  };
  chain_choice: { chains: string[]; selected?: string | null };
  agent_output: { message: string; progress?: number | null };
  input_required: {
    requestId: string;
    message: string;
    schema: JsonSchema;
    prefilled?: Record<string, unknown>;
  };
  inputs_provided: { values: FormValue[] };
  invoice: InvoiceData;
  payment_confirmation: {
    amount: string;
    token: string;
    limit: string;
    state?: "open" | "approved" | "declined";
  };
  principal_released: {
    amount: string;
    token: string;
    agentName: string;
    networkFee: string;
    txHash?: string | null;
    explorerTx?: string | null;
  };
  job_update: { text: string; tone?: "info" | "success" | "warning" | "danger" | "muted" };
  job_done: {
    message: string;
    details?: unknown;
    spendReport?: SpendLine[];
    acceptBy?: string | null;
    state: "delivered" | "accepted" | "disputed";
  };
  review_prompt: { rating?: number; comment?: string; drafted?: boolean; posted?: boolean };
  user_prompt: { question: string; choices?: string[]; answer?: string | null };
  session_redirect: { href: string; reason: string };
  error: { message: string };
  session_closed: { reason: string };
};

export type FeedKind = keyof FeedEventData;

export type FeedEvent<K extends FeedKind = FeedKind> = {
  [P in K]: {
    seq: number;
    at: string;
    side: Side;
    kind: P;
    jobId?: string | null;
    jobLabel?: string | null;
    data: FeedEventData[P];
  };
}[K];
