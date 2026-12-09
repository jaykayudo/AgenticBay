"use client";

import { useState } from "react";

import { StatusBadge, toast } from "@/components/kit";
import { CmcAttribution, UsdHint } from "@/components/market/attribution";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { Json } from "@/lib/admin/types";
import { errorMessage } from "@/lib/api/errors";

import {
  AdminPage,
  BaseAmount,
  DataTable,
  DateTime,
  Loaded,
  Panel,
  ReasonDialog,
  Select,
  UrlTabs,
  fromBase,
  useTab,
} from "../kit";
import { TransfersTable, str } from "../records";

type Usd = string | null;
type FeeRow = {
  chain: string;
  token: string;
  fees: {
    address: string | null;
    availableBase: Record<string, string>;
    unclaimedRefundsBase: string;
    polledBase: string;
    availableUsd?: Record<string, Usd>;
  };
  gas: { address: string | null; token: string; polledBase: string; polledUsd?: Usd };
  last30Days: {
    platformFeeBase: string;
    networkFeeBase: string;
    gasSpentBase: Record<string, string>;
    platformFeeUsd?: Usd;
    gasSpentUsd?: Record<string, Usd>;
  };
  // USD values are estimates from the price oracle (Phase 20), never used for money
  attribution?: string | null;
};

const CHAINS = ["ARC", "SOLANA", "STELLAR"];

/** Fee revenue, withdrawals to treasury (by approval), gas funding and treasury addresses. */
export function TreasuryAndFees() {
  const role = useAdminSession((s) => s.admin?.role);
  const report = useAdminQuery<FeeRow[]>("/admin/fees/report");
  const treasury = useAdminQuery<Json[]>("/admin/treasury-addresses");
  const requestWithdrawal = useAdminMutation<{
    treasuryId: string;
    sub: string;
    amount: string;
    reason: string;
  }>("POST", "/admin/approvals", (v) => ({
    kind: "FEE_WITHDRAWAL",
    payload: { treasury_address_id: v.treasuryId, sub_account: v.sub, amount: v.amount },
    reason: v.reason,
  }));
  const fundGas = useAdminMutation<{ chain: string; amount: string; reason: string }>(
    "POST",
    "/admin/gas-funding"
  );
  const addTreasury = useAdminMutation<{ chain: string; address: string; label: string }>(
    "POST",
    "/admin/treasury-addresses",
    (v) => ({
      chain: v.chain,
      token: "USDC",
      address: v.address,
      label: v.label,
    })
  );
  const removeTreasury = useAdminMutation<string>(
    "DELETE",
    (id) => `/admin/treasury-addresses/${id}`,
    () => undefined
  );

  const [dialog, setDialog] = useState<"withdraw" | "gas" | "treasury" | null>(null);
  const [chain, setChain] = useState("ARC");
  const [amount, setAmount] = useState("");
  const [sub, setSub] = useState("platform_fee");
  const [treasuryId, setTreasuryId] = useState("");
  const [address, setAddress] = useState("");
  const [label, setLabel] = useState("");
  const activeTreasury = (treasury.data ?? []).filter((t) => t.isActive);

  return (
    <AdminPage
      title="Treasury and fees"
      description="What the platform earned per chain, and moving it out."
      actions={
        can(role, "money.write") ? (
          <>
            <Button variant="outline" onClick={() => setDialog("gas")}>
              Fund gas…
            </Button>
            <Button
              onClick={() => {
                setTreasuryId(String(activeTreasury[0]?.id ?? ""));
                setDialog("withdraw");
              }}
            >
              Withdraw fees…
            </Button>
          </>
        ) : null
      }
    >
      <Loaded query={report}>
        {(rows) => (
          <Panel title="Fee report">
            <DataTable
              caption="Fee report"
              rows={rows}
              rowKey={(r) => r.chain}
              columns={[
                { header: "Chain", cell: (r) => r.chain },
                {
                  header: "Platform fees",
                  cell: (r) => (
                    <>
                      <BaseAmount base={r.fees.availableBase.platform_fee ?? "0"} token={r.token} />
                      <UsdHint usd={r.fees.availableUsd?.platform_fee} />
                    </>
                  ),
                },
                {
                  header: "Network fees",
                  cell: (r) => (
                    <>
                      <BaseAmount base={r.fees.availableBase.network_fee ?? "0"} token={r.token} />
                      <UsdHint usd={r.fees.availableUsd?.network_fee} />
                    </>
                  ),
                },
                {
                  header: "Unclaimed refunds",
                  cell: (r) => <BaseAmount base={r.fees.unclaimedRefundsBase} token={r.token} />,
                },
                {
                  header: "Gas wallet",
                  cell: (r) => (
                    <>
                      <BaseAmount base={r.gas.polledBase} token={r.gas.token} />
                      <UsdHint usd={r.gas.polledUsd} />
                    </>
                  ),
                },
                {
                  header: "Fees, 30 days",
                  cell: (r) => (
                    <>
                      <BaseAmount base={r.last30Days.platformFeeBase} token={r.token} />
                      <UsdHint usd={r.last30Days.platformFeeUsd} />
                    </>
                  ),
                },
                {
                  header: "Gas spent, 30 days",
                  cell: (r) =>
                    Object.keys(r.last30Days.gasSpentBase).length
                      ? Object.entries(r.last30Days.gasSpentBase).map(([t, v]) => (
                          <span key={t} className="block">
                            {fromBase(v, t)} {t}
                            <UsdHint usd={r.last30Days.gasSpentUsd?.[t]} />
                          </span>
                        ))
                      : "—",
                },
              ]}
            />
            {rows.some((r) => r.attribution) ? <CmcAttribution className="px-3 py-2" /> : null}
          </Panel>
        )}
      </Loaded>
      <Loaded query={treasury}>
        {(rows) => (
          <Panel
            title="Treasury addresses"
            actions={
              can(role, "treasury.write") ? (
                <Button size="sm" variant="outline" onClick={() => setDialog("treasury")}>
                  Add address…
                </Button>
              ) : null
            }
          >
            <DataTable
              caption="Treasury addresses"
              rows={rows}
              rowKey={(t) => str(t, "id")}
              empty="No treasury address: fees can't be withdrawn until a superadmin adds one."
              columns={[
                { header: "Label", cell: (t) => str(t, "label") || "—" },
                { header: "Chain", cell: (t) => `${str(t, "chain")} ${str(t, "token")}` },
                {
                  header: "Address",
                  cell: (t) => <code className="break-all">{str(t, "address")}</code>,
                },
                { header: "Active", cell: (t) => (t.isActive ? "Yes" : "Removed") },
                { header: "Added", cell: (t) => <DateTime value={str(t, "addedAt")} /> },
                {
                  header: "",
                  cell: (t) =>
                    can(role, "treasury.write") && t.isActive ? (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={async () => {
                          await removeTreasury.mutateAsync(str(t, "id"));
                          toast.success("Removed");
                        }}
                      >
                        Remove
                      </Button>
                    ) : null,
                },
              ]}
            />
          </Panel>
        )}
      </Loaded>

      <ReasonDialog
        open={dialog === "withdraw"}
        onOpenChange={(next) => !next && setDialog(null)}
        title="Withdraw fees"
        description="Creates an approval; a second admin approves it with a TOTP code before it's sent."
        confirmLabel="Request approval"
        onConfirm={async (reason) => {
          await requestWithdrawal.mutateAsync({ treasuryId, sub, amount: amount.trim(), reason });
          setAmount("");
          toast.success("Approval requested");
        }}
      >
        <Select
          label="To"
          value={treasuryId}
          onChange={setTreasuryId}
          options={activeTreasury.map((t) => ({
            value: str(t, "id"),
            label: `${str(t, "label") || str(t, "address").slice(0, 10)} (${str(t, "chain")})`,
          }))}
        />
        <Select
          label="From"
          value={sub}
          onChange={setSub}
          options={[
            { value: "platform_fee", label: "Platform fees" },
            { value: "network_fee", label: "Network fees" },
          ]}
        />
        <div className="space-y-1">
          <Label htmlFor="withdraw-amount">Amount (USDC)</Label>
          <Input
            id="withdraw-amount"
            inputMode="decimal"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
          />
        </div>
      </ReasonDialog>
      <ReasonDialog
        open={dialog === "gas"}
        onOpenChange={(next) => !next && setDialog(null)}
        title="Fund a gas wallet"
        description="Moves USDC from the chain's FEES wallet to its GAS wallet (no approval; audited)."
        confirmLabel="Fund"
        onConfirm={async (reason) => {
          await fundGas.mutateAsync({ chain, amount: amount.trim(), reason });
          setAmount("");
          toast.success("Gas funding sent");
        }}
      >
        <Select
          label="Chain"
          value={chain}
          onChange={setChain}
          options={CHAINS.map((c) => ({ value: c, label: c }))}
        />
        <div className="space-y-1">
          <Label htmlFor="gas-amount">Amount</Label>
          <Input
            id="gas-amount"
            inputMode="decimal"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
          />
        </div>
      </ReasonDialog>
      <ReasonDialog
        open={dialog === "treasury"}
        onOpenChange={(next) => !next && setDialog(null)}
        title="Add a treasury address"
        description="Fee withdrawals can only go to these addresses."
        label="Label"
        minLength={1}
        confirmLabel="Add"
        onConfirm={async (value) => {
          await addTreasury.mutateAsync({ chain, address: address.trim(), label: value || label });
          setAddress("");
          setLabel("");
          toast.success("Added");
        }}
      >
        <Select
          label="Chain"
          value={chain}
          onChange={setChain}
          options={CHAINS.map((c) => ({ value: c, label: c }))}
        />
        <div className="space-y-1">
          <Label htmlFor="treasury-address">Address</Label>
          <Input
            id="treasury-address"
            value={address}
            onChange={(e) => setAddress(e.target.value)}
          />
        </div>
      </ReasonDialog>
    </AdminPage>
  );
}

/** Network fees per chain and token, against the gas actually paid. */
export function NetworkFees() {
  const fees = useAdminQuery<{
    fees: Json[];
    averageGas30d: Record<string, { token: string; averageBase: string; count: number }>;
    // From 30-day gas and current prices (Phase 20): a suggestion, never applied
    suggested?: Record<
      string,
      {
        token: string;
        amountBase: string | null;
        gasToken: string;
        priceAsOf: string | null;
        reason: string | null;
      }
    >;
    attribution?: string | null;
  }>("/admin/network-fees");
  const update = useAdminMutation<{
    chain: string;
    token: string;
    amountBase: string;
    reason: string;
  }>(
    "PUT",
    (v) => `/admin/network-fees/${v.chain}/${v.token}`,
    (v) => ({ amountBase: v.amountBase, reason: v.reason, isActive: true })
  );
  const setup = useAdminQuery<{ chains: { chain: string; token: string }[] }>(
    "/admin/setup-status"
  );
  const [editing, setEditing] = useState<Json | null>(null);
  const [value, setValue] = useState("");
  const withUnset = (rows: Json[]): Json[] => {
    const have = new Set(rows.map((f) => `${str(f, "chain")}/${str(f, "token")}`));
    const unset = (setup.data?.chains ?? [])
      .filter((c) => !have.has(`${c.chain}/${c.token}`))
      .map((c) => ({ id: `unset-${c.chain}`, chain: c.chain, token: c.token, unset: true }));
    return [...unset, ...rows];
  };
  return (
    <AdminPage
      title="Network fees"
      description="What each payout leg charges for gas, per chain and token (base units). A chain without one takes no payments."
    >
      <Loaded query={fees}>
        {(d) => (
          <DataTable
            caption="Network fees"
            rows={withUnset(d.fees)}
            rowKey={(f) => str(f, "id")}
            empty="No network fees set."
            columns={[
              { header: "Chain", cell: (f) => `${str(f, "chain")} ${str(f, "token")}` },
              {
                header: "Fee per leg",
                cell: (f) =>
                  f.unset ? (
                    <span className="font-medium text-status-danger">Not set</span>
                  ) : (
                    <BaseAmount base={str(f, "amountBase")} token={str(f, "token")} />
                  ),
              },
              {
                header: "Avg gas paid, 30 days",
                cell: (f) => {
                  const g = d.averageGas30d[str(f, "chain")];
                  return g ? `${fromBase(g.averageBase, g.token)} ${g.token} (${g.count} tx)` : "—";
                },
              },
              { header: "Active", cell: (f) => (f.isActive ? "Yes" : "No") },
              { header: "Updated", cell: (f) => <DateTime value={str(f, "updatedAt") || null} /> },
              {
                header: "",
                cell: (f) => (
                  <Button
                    size="sm"
                    variant={f.unset ? "default" : "outline"}
                    onClick={() => {
                      setValue(f.unset ? "" : str(f, "amountBase"));
                      setEditing(f);
                    }}
                  >
                    {f.unset ? "Set…" : "Change…"}
                  </Button>
                ),
              },
            ]}
          />
        )}
      </Loaded>
      <ReasonDialog
        open={editing !== null}
        onOpenChange={(next) => !next && setEditing(null)}
        title={`Network fee on ${str(editing ?? {}, "chain")}`}
        description="Applies to new invoices; every invoice minimum must stay above it."
        confirmLabel="Save"
        onConfirm={async (reason) => {
          await update.mutateAsync({
            chain: str(editing ?? {}, "chain"),
            token: str(editing ?? {}, "token"),
            amountBase: value.trim(),
            reason,
          });
          toast.success("Saved");
        }}
      >
        <div className="space-y-1">
          <Label htmlFor="fee-base">Fee in base units</Label>
          <Input
            id="fee-base"
            inputMode="numeric"
            value={value}
            onChange={(e) => setValue(e.target.value.replace(/\D/g, ""))}
          />
          <p className="text-muted-foreground">
            = {fromBase(value || "0", str(editing ?? {}, "token"))} {str(editing ?? {}, "token")}
          </p>
          <FeeSuggestion
            suggestion={fees.data?.suggested?.[str(editing ?? {}, "chain")]}
            attribution={fees.data?.attribution}
            onUse={setValue}
          />
        </div>
      </ReasonDialog>
    </AdminPage>
  );
}

/** The suggested fee for a chain (30-day gas × current price + 20 %); the admin decides. */
function FeeSuggestion({
  suggestion,
  attribution,
  onUse,
}: {
  suggestion?: {
    token: string;
    amountBase: string | null;
    gasToken: string;
    priceAsOf: string | null;
    reason: string | null;
  };
  attribution?: string | null;
  onUse: (base: string) => void;
}) {
  if (!suggestion) {
    return <p className="text-xs text-muted-foreground">No gas paid in 30 days: no suggestion.</p>;
  }
  if (!suggestion.amountBase) {
    return (
      <p className="text-xs text-muted-foreground">
        No suggestion: the {suggestion.gasToken} price is unavailable.
      </p>
    );
  }
  const amount = suggestion.amountBase;
  return (
    <div className="rounded-md border bg-muted/40 p-2 text-xs">
      <p>
        Suggested:{" "}
        <strong>
          {fromBase(amount, suggestion.token)} {suggestion.token}
        </strong>{" "}
        <span className="text-muted-foreground">
          (30-day average gas
          {suggestion.gasToken === suggestion.token
            ? ""
            : ` in ${suggestion.gasToken} at today's price`}
          , + 20 %)
        </span>{" "}
        <Button type="button" size="xs" variant="outline" onClick={() => onUse(amount)}>
          Use it
        </Button>
      </p>
      {suggestion.priceAsOf && attribution ? <CmcAttribution className="mt-1" /> : null}
    </div>
  );
}

/** Platform and escrow wallets, user wallets, withdrawals and reconciliation. */
export function Wallets() {
  const tab = useTab("platform");
  return (
    <AdminPage
      title="Wallets"
      description="The platform's own wallets, users' wallets, and whether the ledger agrees with the chains."
    >
      <UrlTabs
        tabs={[
          { id: "platform", label: "Platform and escrow" },
          { id: "users", label: "User wallets" },
          { id: "withdrawals", label: "Withdrawals" },
          { id: "reconciliation", label: "Reconciliation" },
        ]}
      />
      {tab === "platform" ? <PlatformWallets /> : null}
      {tab === "users" ? <UserWallets /> : null}
      {tab === "withdrawals" ? <Withdrawals /> : null}
      {tab === "reconciliation" ? <Reconciliation /> : null}
    </AdminPage>
  );
}

type ChainSetup = {
  chain: string;
  missingPlatformWallets: string[];
  escrowWallets: number;
  issues: string[];
};

/** SUPERADMIN: create a chain's FEES and GAS wallets and its escrow (fresh TOTP step-up). */
function ChainSetupPanel() {
  const setup = useAdminQuery<{ chains: ChainSetup[] }>("/admin/setup-status");
  const platform = useAdminMutation<string, { simulatedGasFunded: boolean }>(
    "POST",
    (chain) => `/admin/wallets/platform/${chain}`,
    () => ({})
  );
  const escrow = useAdminMutation<{ chain: string; count: number }>(
    "POST",
    (v) => `/admin/wallets/escrow/${v.chain}`,
    (v) => ({ count: v.count })
  );
  const run = async (action: () => Promise<unknown>, done: string) => {
    try {
      await action();
      toast.success(done);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  return (
    <Loaded query={setup}>
      {(d) => (
        <Panel title="Chain setup">
          <DataTable
            caption="Chain setup"
            rows={d.chains}
            rowKey={(c) => c.chain}
            columns={[
              { header: "Chain", cell: (c) => c.chain },
              {
                header: "Platform wallets",
                cell: (c) =>
                  c.missingPlatformWallets.length
                    ? `Missing ${c.missingPlatformWallets.join(", ")}`
                    : "FEES and GAS",
              },
              { header: "Escrow", cell: (c) => String(c.escrowWallets), className: "tabular" },
              {
                header: "",
                cell: (c) => (
                  <div className="flex flex-wrap gap-2">
                    {c.missingPlatformWallets.length ? (
                      <Button
                        size="sm"
                        disabled={platform.isPending}
                        onClick={() =>
                          run(
                            () => platform.mutateAsync(c.chain),
                            `${c.chain}: FEES and GAS wallets created`
                          )
                        }
                      >
                        Create FEES + GAS
                      </Button>
                    ) : null}
                    <Button
                      size="sm"
                      variant={c.escrowWallets ? "outline" : "default"}
                      disabled={escrow.isPending || (c.chain === "STELLAR" && c.escrowWallets > 0)}
                      onClick={() =>
                        run(
                          () => escrow.mutateAsync({ chain: c.chain, count: 2 }),
                          `${c.chain}: escrow added`
                        )
                      }
                    >
                      {c.chain === "STELLAR" ? "Create escrow account" : "Add 2 escrow addresses"}
                    </Button>
                  </div>
                ),
              },
            ]}
          />
        </Panel>
      )}
    </Loaded>
  );
}

function PlatformWallets() {
  const wallets = useAdminQuery<{ platform: Json[]; escrow: Json[] }>("/admin/wallets");
  const role = useAdminSession((s) => s.admin?.role);
  return (
    <Loaded query={wallets}>
      {(w) => (
        <div className="space-y-3">
          {can(role, "wallets.create") ? <ChainSetupPanel /> : null}
          <Panel title="Platform wallets">
            <DataTable
              caption="Platform wallets"
              rows={w.platform}
              rowKey={(r) => str(r, "id")}
              empty="No platform wallets yet: a superadmin creates them above (or `wallets bootstrap-platform`)."
              columns={[
                { header: "Purpose", cell: (r) => str(r, "purpose") },
                { header: "Chain", cell: (r) => str(r, "chain") },
                {
                  header: "Address",
                  cell: (r) => <code className="break-all">{str(r, "address")}</code>,
                },
                {
                  header: "Custody",
                  cell: (r) => `${str(r, "provider")} · ${str(r, "custodyStatus")}`,
                },
              ]}
            />
          </Panel>
          <Panel title="Escrow wallets">
            <DataTable
              caption="Escrow wallets"
              rows={w.escrow}
              rowKey={(r) => str(r, "id")}
              empty="No escrow wallets."
              columns={[
                { header: "Chain", cell: (r) => str(r, "chain") },
                { header: "Kind", cell: (r) => str(r, "kind") },
                { header: "Status", cell: (r) => str(r, "status") },
                {
                  header: "Address",
                  cell: (r) => <code className="break-all">{str(r, "address")}</code>,
                },
                { header: "Used", cell: (r) => str(r, "timesUsed"), className: "tabular" },
              ]}
            />
          </Panel>
        </div>
      )}
    </Loaded>
  );
}

function UserWallets() {
  const wallets = useAdminQuery<Json[]>("/admin/platform-wallets", { limit: 100 });
  return (
    <Loaded query={wallets}>
      {(rows) => (
        <DataTable
          caption="User platform wallets"
          rows={rows}
          rowKey={(r) => str(r, "id")}
          rowHref={(r) => `/admin/users/${str(r, "userId")}?tab=wallets`}
          empty="No user wallets."
          columns={[
            { header: "User", cell: (r) => str(r, "userId").slice(0, 8) },
            { header: "Chain", cell: (r) => str(r, "chain") },
            {
              header: "State",
              cell: (r) => <StatusBadge kind="activation" status={str(r, "activationStatus")} />,
            },
            { header: "Spendable", cell: (r) => `${str(r, "spendable")} USDC` },
            {
              header: "Address",
              cell: (r) => <code className="break-all">{str(r, "address")}</code>,
            },
          ]}
        />
      )}
    </Loaded>
  );
}

function Withdrawals() {
  const rows = useAdminQuery<Json[]>("/admin/withdrawals");
  return <Loaded query={rows}>{(r) => <TransfersTable rows={r} empty="No withdrawals." />}</Loaded>;
}

function Reconciliation() {
  const drift = useAdminQuery<Json[]>("/admin/reconciliation");
  return (
    <Loaded query={drift}>
      {(rows) => (
        <DataTable
          caption="Reconciliation"
          rows={rows}
          rowKey={(r) => `${str(r, "custodyWalletId")}${str(r, "token")}`}
          empty="Every custodial address agrees with its chain."
          columns={[
            { header: "Chain", cell: (r) => str(r, "chain") },
            {
              header: "Address",
              cell: (r) => <code className="break-all">{str(r, "address")}</code>,
            },
            {
              header: "Ledger",
              cell: (r) => <BaseAmount base={str(r, "ledgerBase")} token={str(r, "token")} />,
            },
            {
              header: "On chain",
              cell: (r) => <BaseAmount base={str(r, "polledBase")} token={str(r, "token")} />,
            },
            {
              header: "Difference",
              cell: (r) => (
                <span className="text-status-danger">
                  <BaseAmount base={str(r, "differenceBase")} token={str(r, "token")} />
                </span>
              ),
            },
          ]}
        />
      )}
    </Loaded>
  );
}
