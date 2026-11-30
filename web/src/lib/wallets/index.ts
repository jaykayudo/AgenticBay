"use client";

import { simulator, walletConnect } from "@/lib/api/queries";

import { evmAdapter } from "./evm";
import { solanaAdapter } from "./solana";
import { stellarAdapter } from "./stellar";
import type { Chain, ChainInfo, PaymentRequest, WalletAdapter } from "./types";

export * from "./types";

const ADAPTERS: Record<Chain, WalletAdapter> = {
  ARC: evmAdapter,
  SOLANA: solanaAdapter,
  STELLAR: stellarAdapter,
};

export function adapterFor(chain: string): WalletAdapter {
  const adapter = ADAPTERS[chain as Chain];
  if (!adapter) throw new Error(`No wallet support for ${chain}`);
  return adapter;
}

const KEY = "ab_connected_wallets";

function remembered(): Record<string, string> {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "{}") as Record<string, string>;
  } catch {
    return {};
  }
}

/** The address connected for a chain in this browser (after it was proved once). */
export function connectedAddress(chain: string): string | null {
  return remembered()[chain] ?? null;
}

/** Forget a removed address, so connecting it again asks for the proof again. */
export function forgetWallet(chain: string, address: string): void {
  const all = remembered();
  if (all[chain] !== address) return;
  delete all[chain];
  try {
    localStorage.setItem(KEY, JSON.stringify(all));
  } catch {
    // storage blocked: nothing remembered anyway
  }
}

function remember(chain: string, address: string): void {
  try {
    localStorage.setItem(KEY, JSON.stringify({ ...remembered(), [chain]: address }));
  } catch {
    // storage blocked: the wallet asks again next time
  }
}

/**
 * Connect the chain's wallet. The first time an address is used it proves
 * ownership (challenge → signature → verify), which also makes it the refund
 * address for invoices paid from it; later connections only select it.
 */
export async function connectWallet(info: ChainInfo): Promise<string> {
  const adapter = adapterFor(info.chain);
  const address = await adapter.connect(info);
  if (connectedAddress(info.chain) !== address) {
    const { message, address: canonical } = await walletConnect().challenge(adapter.chain, address);
    const signature = await adapter.signMessage(address, message);
    await walletConnect().verify(adapter.chain, canonical, signature);
  }
  remember(info.chain, address);
  return address;
}

/**
 * Pay an invoice from the connected wallet; the transaction hash. On a simulated
 * chain (LOCAL, DEMO) there's nothing to sign: the simulator records the payment
 * from the connected address, and the chain "sees" it the same way.
 */
export async function payWithWallet(
  address: string,
  request: PaymentRequest,
  info: ChainInfo
): Promise<string> {
  if (info.simulated) {
    const result = await simulator().deposit({
      chain: request.chain as Chain,
      to_address: request.address,
      to_ref: request.toRef ?? "",
      amount: request.amount,
      from_address: address,
    });
    return result.txHash as string;
  }
  return adapterFor(info.chain).pay(address, request, info);
}
