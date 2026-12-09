"use client";

import { CmcAttribution } from "@/components/market/attribution";
import { useAdminQuery } from "@/lib/admin/client";

import { DataTable, DateTime, KV, Loaded, Muted, Panel } from "../kit";

type Quote = {
  asset: string;
  usd: string | null;
  asOf: string | null;
  source: string | null;
  fresh: boolean;
};

type MarketData = {
  provider: string;
  problem: string | null;
  refreshSeconds: number;
  staleSeconds: number;
  lastSuccessAt: string | null;
  lastError: string | null;
  lastErrorCode: string | null;
  lastErrorAt: string | null;
  lastCreditCount: number | null;
  pausedUntil: string | null;
  coolingDownUntil: string | null;
  quotes: Quote[];
  keyInfo: {
    plan?: Record<string, unknown>;
    today?: Record<string, unknown>;
    month?: Record<string, unknown>;
    error?: string;
  } | null;
};

function usage(part: Record<string, unknown> | undefined): string {
  if (!part) return "—";
  const used = String(part.credits_used ?? "?");
  const left = part.credits_left;
  return left === undefined ? `${used} used` : `${used} used · ${String(left)} left`;
}

function pauseText(m: MarketData): React.ReactNode {
  if (m.pausedUntil) {
    return (
      <span>
        until <DateTime value={m.pausedUntil} />
      </span>
    );
  }
  if (m.coolingDownUntil) {
    return (
      <span>
        backing off until <DateTime value={m.coolingDownUntil} />
      </span>
    );
  }
  return "No";
}

/** The price oracle (Phase 20): provider, refreshes, errors, quotes and credit usage. */
export function MarketDataPanel() {
  const data = useAdminQuery<MarketData>("/admin/market-data", undefined, {
    refetchInterval: 60_000,
  });
  return (
    <Loaded query={data}>
      {(m) => (
        <Panel title="Market data (USD prices)">
          <div className="space-y-3 p-3">
            <KV
              items={[
                ["Provider", m.problem ? `${m.provider}: ${m.problem}` : m.provider],
                [
                  "Last refresh",
                  m.lastSuccessAt ? (
                    <DateTime key="s" value={m.lastSuccessAt} />
                  ) : (
                    <Muted key="s">Never</Muted>
                  ),
                ],
                [
                  "Last error",
                  m.lastError ? (
                    <span key="e" className="text-status-danger">
                      {m.lastErrorCode ? `${m.lastErrorCode}: ` : ""}
                      {m.lastError}
                    </span>
                  ) : (
                    "—"
                  ),
                ],
                ["Paused", <span key="p">{pauseText(m)}</span>],
                [
                  "Refresh",
                  `every ${Math.round(m.refreshSeconds / 60)} min · stale after ${Math.round(
                    m.staleSeconds / 60
                  )} min`,
                ],
                ...(m.keyInfo
                  ? ([
                      ["Credits today", m.keyInfo.error ?? usage(m.keyInfo.today)],
                      ["Credits this month", m.keyInfo.error ? "—" : usage(m.keyInfo.month)],
                    ] as [string, string][])
                  : []),
              ]}
            />
            <DataTable
              caption="Quotes"
              rows={m.quotes}
              rowKey={(q) => q.asset}
              columns={[
                { header: "Asset", cell: (q) => q.asset },
                {
                  header: "USD",
                  cell: (q) => (q.usd ? `$${q.usd}` : "—"),
                  className: "tabular",
                },
                { header: "As of", cell: (q) => (q.asOf ? <DateTime value={q.asOf} /> : "—") },
                {
                  header: "State",
                  cell: (q) =>
                    q.fresh ? "Fresh" : <span className="text-status-warning">Unavailable</span>,
                },
              ]}
            />
            <p className="text-xs text-muted-foreground">
              Prices feed alerts, reports and suggestions only: they never move money.
            </p>
            <CmcAttribution />
          </div>
        </Panel>
      )}
    </Loaded>
  );
}
