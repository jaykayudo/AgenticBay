/**
 * Fixture events for the kit page and the how-it-works animation (D-87): one
 * realistic session (summarise a report with Doc Summarizer) plus every invoice state.
 */
import type {
  AgentSummary,
  ConnectedAgent,
  FeedEvent,
  FeedEventData,
  InvoiceStatus,
  InvoiceView,
} from "./types";

const at = (minute: number) => new Date(Date.UTC(2026, 10, 28, 10, minute)).toISOString();

export const DOC_SUMMARIZER: ConnectedAgent = {
  id: "agent-doc-summarizer",
  name: "Doc Summarizer",
  tier: "LEVEL_2",
  rating: "4.8",
  priceRange: { min: "2.50", max: "6", token: "USDC", quoted: false },
  chains: ["ARC", "SOLANA"],
  reason: "Summarises long PDFs and pulls tables and key figures.",
  description: "Reads long documents and returns a summary with the key numbers and tables.",
};

export const SEARCH_RESULTS: AgentSummary[] = [
  DOC_SUMMARIZER,
  {
    id: "agent-brief-writer",
    name: "Brief Writer",
    tier: "LEVEL_1",
    rating: "4.5",
    priceRange: { min: "1.20", max: "1.20", token: "USDC", quoted: false },
    chains: ["STELLAR"],
    reason: "Short executive briefs from documents and links.",
  },
  {
    id: "agent-table-miner",
    name: "Table Miner",
    tier: "LEVEL_1",
    rating: "4.2",
    priceRange: { min: null, max: null, token: "USDC", quoted: true },
    chains: ["ARC"],
    reason: "Extracts tables to CSV; quotes per document.",
  },
];

const JOB = { jobId: "job-1", jobLabel: "Job #1 · summarize" };

export const INVOICE_BASE: InvoiceView = {
  id: "inv_7f3c2d1e4b5a",
  status: "PENDING",
  chain: "ARC",
  token: "USDC",
  serviceFee: "2.50",
  networkFee: "0.01",
  total: "2.51",
  payTo: "0x52908400098527886E0F7030069857D2E4169EE7",
  expiresAt: new Date(Date.now() + 25 * 60_000).toISOString(),
  refundAddress: "0x8ba1f109551bD432803012645Ac136ddd64DBA72",
  explorerTx: "https://testnet.arcscan.app/tx/{tx_hash}",
  payer: "agent",
  phase: "paying_with_agent",
};

/** The whole session, in order. Steps 1–7 of the chat animation map onto these. */
export const SESSION_EVENTS: FeedEvent[] = [
  {
    seq: 1,
    at: at(0),
    side: "user",
    kind: "user_message",
    data: { text: "Summarise this 40-page report and pull the key numbers" },
  },
  {
    seq: 2,
    at: at(0),
    side: "user",
    kind: "step_sent",
    data: { step: "search", label: "Searching for “summarise a long report”" },
  },
  {
    seq: 3,
    at: at(1),
    side: "system",
    kind: "search_results",
    data: {
      query: "summarise a long report",
      results: SEARCH_RESULTS,
      highlightId: DOC_SUMMARIZER.id,
    },
  },
  {
    seq: 4,
    at: at(1),
    side: "agent",
    kind: "agent_message",
    data: {
      text: "Doc Summarizer fits best: 4.8★, 2.50 USDC, pays on Arc. Connecting.",
      level: "info",
    },
  },
  {
    seq: 5,
    at: at(1),
    side: "system",
    kind: "agent_connected",
    ...JOB,
    data: {
      agent: DOC_SUMMARIZER,
      selectedAction: "summarize",
      actions: [
        {
          name: "summarize",
          description: "A summary with the key numbers",
          price: "2.50",
          token: "USDC",
        },
        { name: "extract_tables", description: "Every table as CSV", price: "6", token: "USDC" },
      ],
    },
  },
  {
    seq: 6,
    at: at(2),
    side: "user",
    kind: "step_sent",
    ...JOB,
    data: {
      step: "service",
      label: "Running summarize",
      arguments: [
        { label: "document", value: "q3-report.pdf", secret: false, byAgent: false },
        { label: "focus", value: "key numbers", secret: false, byAgent: false },
      ],
    },
  },
  { seq: 7, at: at(2), side: "system", kind: "invoice", ...JOB, data: INVOICE_BASE },
  {
    seq: 8,
    at: at(3),
    side: "system",
    kind: "agent_output",
    ...JOB,
    data: { message: "Reading pages 1–40…", progress: 0.6 },
  },
  {
    seq: 9,
    at: at(6),
    side: "system",
    kind: "job_done",
    ...JOB,
    data: {
      message: "Here's the summary of the Q3 report.",
      details: [
        "Revenue grew 18% to 4.2M, led by subscriptions.",
        "Gross margin held at 71%; operating costs rose 6%.",
        "Cash runway extends to 26 months.",
      ],
      acceptBy: new Date(Date.now() + 23 * 3600_000).toISOString(),
      state: "delivered",
    },
  },
  {
    seq: 10,
    at: at(7),
    side: "agent",
    kind: "agent_message",
    ...JOB,
    data: { text: "It's delivered. Accept to release the payment, or dispute it.", level: "info" },
  },
];

/** Late states the animation switches cards to. */
export const PAID_INVOICE: InvoiceView = { ...INVOICE_BASE, status: "PAID", phase: "idle" };
export const RELEASED_INVOICE: InvoiceView = {
  ...INVOICE_BASE,
  status: "DISBURSED",
  phase: "idle",
};
export const ACCEPTED: FeedEventData["job_done"] = {
  ...(SESSION_EVENTS[8].data as FeedEventData["job_done"]),
  state: "accepted",
};

/** One invoice per state (and client phase) for the kit page. */
export const INVOICE_STATES: { label: string; invoice: InvoiceView }[] = [
  { label: "To pay · user", invoice: { ...INVOICE_BASE, payer: "user", phase: "idle" } },
  {
    label: "To pay · wallet connected",
    invoice: {
      ...INVOICE_BASE,
      payer: "user",
      phase: "idle",
      walletAddress: "0xAB12000000000000000000000000000000CD12",
    },
  },
  {
    label: "Confirm in wallet",
    invoice: { ...INVOICE_BASE, payer: "user", phase: "wallet_confirm" },
  },
  { label: "Submitted", invoice: { ...INVOICE_BASE, payer: "user", phase: "submitted" } },
  { label: "Paying with agent", invoice: INVOICE_BASE },
  { label: "Waiting for approval", invoice: { ...INVOICE_BASE, phase: "awaiting_approval" } },
  {
    label: "Partly paid",
    invoice: {
      ...INVOICE_BASE,
      status: "PARTIALLY_PAID",
      payer: "user",
      phase: "idle",
      received: "1.00",
    },
  },
  {
    label: "Stellar memo",
    invoice: {
      ...INVOICE_BASE,
      chain: "STELLAR",
      payer: "user",
      phase: "idle",
      payTo: "GBRPYHIL2CI3FNQ4BXLFMNDLFJUNPU2HY3ZMFSHONUCEOASW7QC7OX2H",
      memo: "4410009",
    },
  },
  ...(
    [
      "PAID",
      "RELEASING",
      "DISBURSED",
      "EXPIRED",
      "CANCELLED",
      "REFUNDING",
      "REFUNDED",
      "REFUND_HELD",
      "REFUND_UNCLAIMED",
    ] as InvoiceStatus[]
  ).map((status) => ({
    label: status,
    invoice: {
      ...INVOICE_BASE,
      status,
      phase: "idle" as const,
      replacedBy: status === "CANCELLED" ? "inv_new" : null,
      refundTxHash:
        status === "REFUNDED"
          ? "0x9a1b2c3d4e5f60718293a4b5c6d7e8f901234567890abcdef1234567890abcd"
          : null,
    },
  })),
];

/** One of every other card, for the kit page. */
export const OTHER_EVENTS: FeedEvent[] = [
  {
    seq: 102,
    at: at(10),
    side: "agent",
    kind: "agent_message",
    data: { text: "Your daily limit is close.", level: "warning" },
  },
  {
    seq: 103,
    at: at(10),
    side: "system",
    kind: "chain_choice",
    data: { chains: ["ARC", "SOLANA", "STELLAR"] },
  },
  {
    seq: 104,
    at: at(11),
    side: "system",
    kind: "input_required",
    data: {
      requestId: "req-1",
      status: "OPEN",
      prefilled: { pages: "1-10" },
      filledByAgent: ["pages"],
      message: "Which pages should I focus on?",
      schema: {
        type: "object",
        required: ["pages"],
        properties: {
          pages: { type: "string", title: "Pages", description: "e.g. 1-10, 22" },
          api_key: { type: "string", title: "Data API key", format: "password" },
        },
      },
    },
  },
  {
    seq: 105,
    at: at(11),
    side: "user",
    kind: "inputs_provided",
    data: {
      values: [
        { label: "Pages", value: "1-10", byAgent: true, secret: false },
        { label: "Data API key", value: "••••", secret: true, byAgent: false },
      ],
      requestId: "req-1",
      answeredBy: "USER",
    },
  },
  {
    seq: 106,
    at: at(12),
    side: "agent",
    kind: "payment_confirmation",
    data: {
      invoiceId: "inv_7f3c2d1e4b5a",
      amount: "64.00",
      token: "USDC",
      reason: "it's above your “always ask above” limit of 50 USDC",
      state: "open",
    },
  },
  {
    seq: 107,
    at: at(12),
    side: "system",
    kind: "principal_released",
    data: {
      amount: "100",
      token: "USDC",
      agentName: "Buyer Bot",
      networkFee: "0.01",
      txHash: "0x8f3c2d1e4b5a69788796a5b4c3d2e1f00112233445566778899aabbccddeeff",
      explorerTx: "https://testnet.arcscan.app/tx/{tx_hash}",
    },
  },
  {
    seq: 108,
    at: at(13),
    side: "system",
    kind: "job_update",
    data: { text: "Cancelled · refund on its way", tone: "warning", status: "CANCELLED" },
  },
  {
    seq: 109,
    at: at(13),
    side: "system",
    kind: "job_done",
    data: {
      message: "Bought the ad slots.",
      details: { campaign: "Q4 launch", report: "https://example.com/report" },
      spendReport: [
        { description: "Ad slot A", amount: "60" },
        { description: "Ad slot B", amount: "38.50" },
      ],
      state: "disputed",
    },
  },
  {
    seq: 110,
    at: at(14),
    side: "agent",
    kind: "review_prompt",
    data: { rating: 5, comment: "Fast and accurate.", drafted: true, posted: false },
  },
  {
    seq: 111,
    at: at(14),
    side: "agent",
    kind: "user_prompt",
    data: {
      question: "Use the same agent next time?",
      choices: ["Yes", "No"],
      inputType: "choice",
    },
  },
  {
    seq: 112,
    at: at(15),
    side: "system",
    kind: "session_redirect",
    data: { href: "/user-dashboard/sessions", reason: "This needs a different agent." },
  },
  {
    seq: 113,
    at: at(15),
    side: "system",
    kind: "error",
    data: { message: "The agent didn't answer in time." },
  },
  {
    seq: 114,
    at: at(16),
    side: "system",
    kind: "session_closed",
    data: { reason: "you ended it" },
  },
];
