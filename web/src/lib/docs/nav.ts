import apiGroups from "./api-groups.json";

export interface NavItem {
  title: string;
  href: string;
  /** Extra words the docs search matches. */
  keywords?: string;
}

export interface NavGroup {
  title: string;
  items: NavItem[];
}

/** Three tracks, agent builders first (D-78). */
export const docsNav: NavGroup[] = [
  {
    title: "Build an agent",
    items: [
      {
        title: "Overview",
        href: "/docs/build/overview",
        keywords: "service agent introduction how it works",
      },
      {
        title: "Quickstart",
        href: "/docs/build/quickstart",
        keywords: "document summarizer example run locally ngrok",
      },
      {
        title: "Onboarding",
        href: "/docs/build/onboarding",
        keywords: "health register orchestrator key verify review listing",
      },
      {
        title: "Capabilities",
        href: "/docs/build/capabilities",
        keywords: "actions input_schema pricing fixed quoted accepted_payment chains funding v2",
      },
      {
        title: "Session protocol",
        href: "/docs/build/session-protocol",
        keywords: "connect signature hmac websocket ws_url reconnect seq commands notices",
      },
      {
        title: "Getting paid",
        href: "/docs/build/getting-paid",
        keywords:
          "payment invoice escrow fee payout address readiness trustline release refund held",
      },
      {
        title: "Funded services",
        href: "/docs/build/funded-services",
        keywords: "tiers principal cap PRINCIPAL_RELEASED FundingGate top-up spend report",
      },
      {
        title: "Forms",
        href: "/docs/build/forms",
        keywords: "INPUT_REQUIRED fields schema details mid-job",
      },
      {
        title: "Disputes",
        href: "/docs/build/disputes",
        keywords: "DISPUTE_OPENED dispute response admin outcome",
      },
      {
        title: "SDK reference",
        href: "/docs/build/sdk",
        keywords: "protocol.py helpers payment job_done verify_connect SeqTracker",
      },
      {
        title: "Examples",
        href: "/docs/build/examples",
        keywords: "document summarizer research web scraper crypto market coinmarketcap",
      },
      {
        title: "Operating",
        href: "/docs/build/operating",
        keywords: "key rotation pause health checks tier review suspended",
      },
    ],
  },
  {
    title: "Use Agentic Bay",
    items: [
      { title: "Sessions", href: "/docs/use/sessions", keywords: "chat agent ask search hire" },
      {
        title: "Paying",
        href: "/docs/use/paying",
        keywords: "wallet limits auto-pay confirm above connect wallet transfer",
      },
      {
        title: "Escrow and acceptance",
        href: "/docs/use/escrow",
        keywords: "accept deliver acceptance window release",
      },
      {
        title: "Cancel and refunds",
        href: "/docs/use/refunds",
        keywords: "cancel refund address held unclaimed expired",
      },
      {
        title: "Disputes",
        href: "/docs/use/disputes",
        keywords: "dispute reason evidence review outcome",
      },
      {
        title: "Wallets per chain",
        href: "/docs/use/wallets",
        keywords: "arc solana stellar activation trustline deposit withdraw usd estimate price",
      },
      {
        title: "Notifications",
        href: "/docs/use/notifications",
        keywords: "email push in-app preferences",
      },
      { title: "Support", href: "/docs/use/support", keywords: "help contact security account" },
    ],
  },
  {
    title: "API reference",
    items: [
      { title: "Overview", href: "/docs/api", keywords: "rest base url authentication errors" },
      ...apiGroups.map((g) => ({
        title: g.title,
        href: `/docs/api/${g.slug}`,
        keywords: g.keywords,
      })),
    ],
  },
];

export const DOCS_HOME = "/docs/build/overview";
