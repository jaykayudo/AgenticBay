import { afterEach, describe, expect, it, vi } from "vitest";

import { evmAdapter } from "@/lib/wallets/evm";
import { solanaAdapter } from "@/lib/wallets/solana";
import { stellarAdapter } from "@/lib/wallets/stellar";
import type { ChainInfo, PaymentRequest } from "@/lib/wallets/types";

// One test per chain on a mocked provider (Phase 14 risk: wallet SDK churn).

const freighter = vi.hoisted(() => ({
  isConnected: vi.fn(),
  requestAccess: vi.fn(),
  signMessage: vi.fn(),
  getNetworkDetails: vi.fn(),
  signTransaction: vi.fn(),
}));
vi.mock("@stellar/freighter-api", () => freighter);

const stellar = vi.hoisted(() => {
  const built: { destination: string; memo: string | null }[] = [];
  class TransactionBuilder {
    destination = "";
    memo: string | null = null;
    addOperation(op: { destination: string }) {
      this.destination = op.destination;
      return this;
    }
    addMemo(memo: string) {
      this.memo = memo;
      return this;
    }
    setTimeout() {
      return this;
    }
    build() {
      built.push({ destination: this.destination, memo: this.memo });
      return { toXDR: () => `xdr:${this.destination}` };
    }
    static fromXDR(xdr: string) {
      return { xdr };
    }
  }
  const submitted: unknown[] = [];
  return {
    built,
    submitted,
    module: {
      Asset: class {
        constructor(
          public code: string,
          public issuer?: string
        ) {}
      },
      Horizon: {
        Server: class {
          loadAccount = async (address: string) => ({ address });
          submitTransaction = async (tx: unknown) => {
            submitted.push(tx);
            return { hash: "stellar-hash" };
          };
        },
      },
      Networks: { TESTNET: "Test SDF Network ; September 2015" },
      BASE_FEE: "100",
      TransactionBuilder,
      Operation: { payment: (op: { destination: string }) => op },
      Memo: { id: (value: string) => `id:${value}` },
    },
  };
});
vi.mock("@stellar/stellar-sdk", () => stellar.module);

const CHAIN: ChainInfo = {
  chain: "ARC",
  displayName: "Arc Testnet",
  network: "testnet",
  provider: "arc",
  simulated: false,
  logoKey: "arc",
  paymentTokens: [],
  nativeToken: { symbol: "USDC" } as ChainInfo["nativeToken"],
  escrowKind: "contract",
  explorerTxUrl: "https://explorer.example/tx/{hash}",
  evmChainId: 5042002,
  rpcUrl: "https://rpc.example",
};

const REQUEST: PaymentRequest = {
  invoiceId: "inv-1",
  chain: "ARC",
  token: "USDC",
  amount: "2.5",
  address: "0xescrow",
  uri: "ethereum:0xescrow",
  qr: "",
  payerConnected: true,
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  stellar.built.length = 0;
  stellar.submitted.length = 0;
});

describe("EVM adapter (EIP-1193)", () => {
  function stubEthereum(handlers: Record<string, (params?: unknown[]) => unknown>) {
    const calls: { method: string; params?: unknown[] }[] = [];
    vi.stubGlobal("ethereum", {
      request: async ({ method, params }: { method: string; params?: unknown[] }) => {
        calls.push({ method, params });
        const handler = handlers[method];
        if (!handler) throw new Error(`unexpected ${method}`);
        return handler(params);
      },
    });
    return calls;
  }

  it("connects, adds an unknown chain, signs hex and sends the invoice's call", async () => {
    let switched = 0;
    const calls = stubEthereum({
      eth_requestAccounts: () => ["0xabc"],
      wallet_switchEthereumChain: () => {
        if (switched++ === 0) throw Object.assign(new Error("unknown chain"), { code: 4902 });
        return null;
      },
      wallet_addEthereumChain: () => null,
      personal_sign: () => "0xsig",
      eth_sendTransaction: () => "0xhash",
    });

    expect(evmAdapter.available()).toBe(true);
    expect(await evmAdapter.connect(CHAIN)).toBe("0xabc");
    const added = calls.find((c) => c.method === "wallet_addEthereumChain")?.params?.[0] as {
      chainId: string;
      rpcUrls: string[];
      blockExplorerUrls: string[];
    };
    expect(added.chainId).toBe("0x" + (5042002).toString(16));
    expect(added.rpcUrls).toEqual(["https://rpc.example"]);
    expect(added.blockExplorerUrls).toEqual(["https://explorer.example"]);

    expect(await evmAdapter.signMessage("0xabc", "hi")).toBe("0xsig");
    expect(calls.find((c) => c.method === "personal_sign")?.params).toEqual(["0x6869", "0xabc"]);

    const hash = await evmAdapter.pay(
      "0xabc",
      { ...REQUEST, extra: { to: "0xtoken", data: "0xa9059cbb", value: "16" } },
      CHAIN
    );
    expect(hash).toBe("0xhash");
    expect(calls.at(-1)?.params?.[0]).toEqual({
      from: "0xabc",
      to: "0xtoken",
      data: "0xa9059cbb",
      value: "0x10",
    });
  });

  it("refuses an invoice without call data", async () => {
    stubEthereum({ wallet_switchEthereumChain: () => null });
    await expect(evmAdapter.pay("0xabc", { ...REQUEST, extra: {} }, CHAIN)).rejects.toThrow(
      "can't be paid from a wallet"
    );
  });
});

describe("Solana adapter (injected wallet)", () => {
  it("connects and returns the signature in base64", async () => {
    const signMessage = vi.fn(async (_message: Uint8Array) => ({
      signature: new Uint8Array([1, 2, 3]),
    }));
    vi.stubGlobal("phantom", {
      solana: {
        connect: async () => ({ publicKey: { toString: () => "SoLaNaPubKey" } }),
        signMessage,
        signAndSendTransaction: vi.fn(),
      },
    });

    expect(solanaAdapter.available()).toBe(true);
    expect(await solanaAdapter.connect(CHAIN)).toBe("SoLaNaPubKey");
    expect(await solanaAdapter.signMessage("SoLaNaPubKey", "hi")).toBe("AQID");
    expect(new TextDecoder().decode(signMessage.mock.calls[0][0] as Uint8Array)).toBe("hi");
  });

  it("needs a public RPC to pay", async () => {
    vi.stubGlobal("phantom", { solana: { connect: vi.fn() } });
    await expect(
      solanaAdapter.pay("SoLaNaPubKey", REQUEST, { ...CHAIN, chain: "SOLANA", rpcUrl: null })
    ).rejects.toThrow("aren't set up");
  });
});

describe("Stellar adapter (Freighter)", () => {
  const STELLAR: ChainInfo = { ...CHAIN, chain: "STELLAR", evmChainId: null };
  const PAY: PaymentRequest = {
    ...REQUEST,
    chain: "STELLAR",
    address: "GESCROW",
    toRef: "42",
    uri: "web+stellar:pay?destination=GESCROW&asset_code=USDC&asset_issuer=GISSUER",
    extra: { muxed_address: "MESCROW42" },
  };

  it("connects and signs through Freighter", async () => {
    freighter.isConnected.mockResolvedValue({ isConnected: true });
    freighter.requestAccess.mockResolvedValue({ address: "GPAYER" });
    freighter.signMessage.mockResolvedValue({ signedMessage: "c2ln" });

    expect(await stellarAdapter.connect(STELLAR)).toBe("GPAYER");
    expect(await stellarAdapter.signMessage("GPAYER", "hi")).toBe("c2ln");
    expect(freighter.signMessage).toHaveBeenCalledWith("hi", { address: "GPAYER" });
  });

  it("reports a missing Freighter", async () => {
    freighter.isConnected.mockResolvedValue({ isConnected: false });
    await expect(stellarAdapter.connect(STELLAR)).rejects.toThrow("Freighter isn't installed");
  });

  it("pays the muxed address, or G + memo id when the wallet refuses it", async () => {
    freighter.getNetworkDetails.mockResolvedValue({ networkPassphrase: "Test" });
    freighter.signTransaction
      .mockResolvedValueOnce({ error: { message: "muxed not supported" } })
      .mockResolvedValueOnce({ signedTxXdr: "signed" });

    expect(await stellarAdapter.pay("GPAYER", PAY, STELLAR)).toBe("stellar-hash");
    expect(stellar.built).toEqual([
      { destination: "MESCROW42", memo: null },
      { destination: "GESCROW", memo: "id:42" },
    ]);
    expect(stellar.submitted).toEqual([{ xdr: "signed" }]);
  });
});
