import type { components } from "@/lib/api/schema";

export type PlatformWallet = components["schemas"]["PlatformWalletRead"];
export type ConnectedAddress = components["schemas"]["ConnectedAddressRead"];
export type ChainInfo = components["schemas"]["ChainRead"];
export type ChainId = "ARC" | "SOLANA" | "STELLAR";

/** The address's page on the chain's explorer (none on a simulated chain). */
export function explorerAddress(info: ChainInfo | undefined, address: string): string | null {
  if (!info || info.simulated || !info.explorerTxUrl.includes("tx/{tx_hash}")) return null;
  const kind = info.chain === "STELLAR" ? "account" : "address";
  return info.explorerTxUrl.replace("tx/{tx_hash}", `${kind}/${address}`);
}

/** "Simulated" on LOCAL/DEMO chains, else the network ("testnet"). */
export function networkTag(info: ChainInfo | undefined): string {
  if (!info) return "";
  return info.simulated
    ? "Simulated"
    : info.network.charAt(0).toUpperCase() + info.network.slice(1);
}

/** The USDC token of a chain (what the wallet pays and withdraws). */
export const USDC = "USDC";

export function tokenPage(chain: string, token: string = USDC): string {
  return `/user-dashboard/wallet/${chain.toLowerCase()}/${token.toLowerCase()}`;
}
