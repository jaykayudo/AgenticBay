import { type ChainInfo, type PaymentRequest, type WalletAdapter, WalletError } from "./types";

type Eip1193 = { request: (args: { method: string; params?: unknown[] }) => Promise<unknown> };

function provider(): Eip1193 | null {
  if (typeof window === "undefined") return null;
  return ((window as unknown as { ethereum?: Eip1193 }).ethereum ?? null) as Eip1193 | null;
}

function toHex(text: string): string {
  return (
    "0x" +
    Array.from(new TextEncoder().encode(text), (b) => b.toString(16).padStart(2, "0")).join("")
  );
}

/** Arc (EVM): any injected EIP-1193 wallet (MetaMask, Rabby, Coinbase Wallet, …). */
export const evmAdapter: WalletAdapter = {
  chain: "ARC",
  label: "MetaMask or another browser wallet",
  available: () => provider() !== null,

  async connect(info: ChainInfo) {
    const eth = provider();
    if (!eth) throw new WalletError("No browser wallet found. Install MetaMask or Rabby.");
    const accounts = (await eth.request({ method: "eth_requestAccounts" })) as string[];
    if (!accounts?.length) throw new WalletError("The wallet didn't share an address.");
    if (info.evmChainId && !info.simulated) await switchChain(eth, info);
    return accounts[0];
  },

  async signMessage(address: string, message: string) {
    const eth = provider();
    if (!eth) throw new WalletError("No browser wallet found.");
    return (await eth.request({
      method: "personal_sign",
      params: [toHex(message), address],
    })) as string;
  },

  async pay(address: string, request: PaymentRequest, info: ChainInfo) {
    const eth = provider();
    if (!eth) throw new WalletError("No browser wallet found.");
    await switchChain(eth, info);
    const extra = request.extra as { to?: string; data?: string; value?: string };
    if (!extra.to || !extra.data)
      throw new WalletError("This invoice can't be paid from a wallet.");
    const value = BigInt(extra.value || "0");
    return (await eth.request({
      method: "eth_sendTransaction",
      params: [{ from: address, to: extra.to, data: extra.data, value: "0x" + value.toString(16) }],
    })) as string;
  },
};

async function switchChain(eth: Eip1193, info: ChainInfo): Promise<void> {
  if (!info.evmChainId) return;
  const chainId = "0x" + info.evmChainId.toString(16);
  try {
    await eth.request({ method: "wallet_switchEthereumChain", params: [{ chainId }] });
  } catch (error) {
    if ((error as { code?: number }).code !== 4902 || !info.rpcUrl) throw error;
    await eth.request({
      method: "wallet_addEthereumChain",
      params: [
        {
          chainId,
          chainName: info.displayName,
          rpcUrls: [info.rpcUrl],
          nativeCurrency: {
            name: info.nativeToken.symbol,
            symbol: info.nativeToken.symbol,
            decimals: 18,
          },
          blockExplorerUrls: [info.explorerTxUrl.split("/tx/")[0]],
        },
      ],
    });
  }
}
