import type { components } from "@/lib/api/schema";

export type Chain = "ARC" | "SOLANA" | "STELLAR";
export type PaymentRequest = components["schemas"]["PaymentRequestRead"];
export type ChainInfo = components["schemas"]["ChainRead"];

/**
 * One wallet per chain behind a single interface (D-84, D-98). Each adapter loads
 * its SDK only when used, so the chat page stays light.
 */
export interface WalletAdapter {
  readonly chain: Chain;
  /** "MetaMask or another browser wallet", "Phantom, Solflare or Backpack", … */
  readonly label: string;
  /** A wallet extension is installed. */
  available(): boolean;
  /** Ask the wallet for its address (opens the wallet). */
  connect(info: ChainInfo): Promise<string>;
  /** Sign a plain-text message; the signature in a form the backend reads. */
  signMessage(address: string, message: string): Promise<string>;
  /** Send the payment on a real chain; the transaction hash. */
  pay(address: string, request: PaymentRequest, info: ChainInfo): Promise<string>;
}

export class WalletError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WalletError";
  }
}
