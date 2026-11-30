import { type ChainInfo, type PaymentRequest, type WalletAdapter, WalletError } from "./types";

type SolanaProvider = {
  publicKey?: { toString(): string } | null;
  connect(): Promise<{ publicKey: { toString(): string } }>;
  signMessage(
    message: Uint8Array,
    display?: string
  ): Promise<{ signature: Uint8Array } | Uint8Array>;
  signAndSendTransaction(tx: unknown): Promise<{ signature: string }>;
};

const MEMO_PROGRAM = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr";

function provider(): SolanaProvider | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    phantom?: { solana?: SolanaProvider };
    solflare?: SolanaProvider;
    backpack?: SolanaProvider;
    solana?: SolanaProvider;
  };
  return w.phantom?.solana ?? w.solflare ?? w.backpack ?? w.solana ?? null;
}

/** `solana:<recipient>?amount=&spl-token=&memo=` (a Solana Pay transfer request). */
export function parseSolanaPay(uri: string): {
  recipient: string;
  amount: string;
  splToken: string | null;
  memo: string | null;
} {
  const [head, query = ""] = uri.replace(/^solana:/, "").split("?");
  const params = new URLSearchParams(query);
  return {
    recipient: decodeURIComponent(head),
    amount: params.get("amount") ?? "0",
    splToken: params.get("spl-token"),
    memo: params.get("memo"),
  };
}

/** "2.5" with 6 decimals → 2500000n, without floating point. */
export function toBase(amount: string, decimals: number): bigint {
  const [whole, fraction = ""] = amount.split(".");
  return BigInt((whole || "0") + fraction.padEnd(decimals, "0").slice(0, decimals));
}

function base64(bytes: Uint8Array): string {
  let text = "";
  for (const b of bytes) text += String.fromCharCode(b);
  return btoa(text);
}

/** Solana: Phantom, Solflare or Backpack; an SPL transfer built from the Solana Pay URL. */
export const solanaAdapter: WalletAdapter = {
  chain: "SOLANA",
  label: "Phantom, Solflare or Backpack",
  available: () => provider() !== null,

  async connect() {
    const wallet = provider();
    if (!wallet)
      throw new WalletError("No Solana wallet found. Install Phantom, Solflare or Backpack.");
    const { publicKey } = await wallet.connect();
    return publicKey.toString();
  },

  async signMessage(_address: string, message: string) {
    const wallet = provider();
    if (!wallet) throw new WalletError("No Solana wallet found.");
    const signed = await wallet.signMessage(new TextEncoder().encode(message), "utf8");
    return base64(signed instanceof Uint8Array ? signed : signed.signature);
  },

  async pay(address: string, request: PaymentRequest, info: ChainInfo) {
    const wallet = provider();
    if (!wallet) throw new WalletError("No Solana wallet found.");
    if (!info.rpcUrl)
      throw new WalletError("Solana payments from a wallet aren't set up on this deployment.");
    const { recipient, amount, splToken, memo } = parseSolanaPay(request.uri);
    if (!splToken) throw new WalletError("The payment request names no token.");
    const [web3, spl] = await Promise.all([import("@solana/web3.js"), import("@solana/spl-token")]);
    const connection = new web3.Connection(info.rpcUrl, "confirmed");
    const payer = new web3.PublicKey(address);
    const mint = new web3.PublicKey(splToken);
    const to = new web3.PublicKey(recipient);
    const { decimals } = await spl.getMint(connection, mint);
    const from = spl.getAssociatedTokenAddressSync(mint, payer);
    const toAta = spl.getAssociatedTokenAddressSync(mint, to, true);
    const tx = new web3.Transaction().add(
      spl.createAssociatedTokenAccountIdempotentInstruction(payer, toAta, to, mint),
      spl.createTransferCheckedInstruction(
        from,
        mint,
        toAta,
        payer,
        toBase(amount, decimals),
        decimals
      )
    );
    if (memo) {
      tx.add(
        new web3.TransactionInstruction({
          programId: new web3.PublicKey(MEMO_PROGRAM),
          keys: [],
          data: new TextEncoder().encode(memo) as unknown as Buffer,
        })
      );
    }
    tx.feePayer = payer;
    tx.recentBlockhash = (await connection.getLatestBlockhash()).blockhash;
    const { signature } = await wallet.signAndSendTransaction(tx);
    return signature;
  },
};
