import { type ChainInfo, type PaymentRequest, type WalletAdapter, WalletError } from "./types";

/** Stellar: Freighter. Pays the invoice's muxed address, or G + memo id if refused. */
export const stellarAdapter: WalletAdapter = {
  chain: "STELLAR",
  label: "Freighter",
  available: () => typeof window !== "undefined",

  async connect() {
    const freighter = await import("@stellar/freighter-api");
    const connected = await freighter.isConnected();
    if (!connected.isConnected) throw new WalletError("Freighter isn't installed.");
    const access = await freighter.requestAccess();
    if (access.error || !access.address)
      throw new WalletError(access.error?.message ?? "Freighter refused access.");
    return access.address;
  },

  async signMessage(address: string, message: string) {
    const freighter = await import("@stellar/freighter-api");
    const signed = await freighter.signMessage(message, { address });
    if (signed.error || !signed.signedMessage)
      throw new WalletError(signed.error?.message ?? "Signing was refused.");
    return typeof signed.signedMessage === "string"
      ? signed.signedMessage
      : bufferToBase64(signed.signedMessage);
  },

  async pay(address: string, request: PaymentRequest, info: ChainInfo) {
    if (!info.rpcUrl)
      throw new WalletError("Stellar payments from a wallet aren't set up on this deployment.");
    const [sdk, freighter] = await Promise.all([
      import("@stellar/stellar-sdk"),
      import("@stellar/freighter-api"),
    ]);
    const query = new URLSearchParams(request.uri.split("?")[1] ?? "");
    const asset = new sdk.Asset(
      query.get("asset_code") ?? "USDC",
      query.get("asset_issuer") ?? undefined
    );
    const server = new sdk.Horizon.Server(info.rpcUrl);
    const network = await freighter.getNetworkDetails();
    const passphrase = network.networkPassphrase || sdk.Networks.TESTNET;
    const account = await server.loadAccount(address);
    const extra = request.extra as { muxed_address?: string; memo?: string };

    const build = (useMuxed: boolean) => {
      const builder = new sdk.TransactionBuilder(account, {
        fee: sdk.BASE_FEE,
        networkPassphrase: passphrase,
      }).addOperation(
        sdk.Operation.payment({
          destination: useMuxed && extra.muxed_address ? extra.muxed_address : request.address,
          asset,
          amount: request.amount,
        })
      );
      if (!useMuxed && (extra.memo || request.toRef))
        builder.addMemo(sdk.Memo.id(String(extra.memo || request.toRef)));
      return builder.setTimeout(180).build();
    };

    for (const useMuxed of extra.muxed_address ? [true, false] : [false]) {
      const signed = await freighter.signTransaction(build(useMuxed).toXDR(), {
        networkPassphrase: passphrase,
        address,
      });
      if (signed.error) {
        if (useMuxed) continue; // the wallet refuses muxed destinations: G + memo id
        throw new WalletError(signed.error.message ?? "Signing was refused.");
      }
      const tx = sdk.TransactionBuilder.fromXDR(signed.signedTxXdr, passphrase);
      const result = await server.submitTransaction(tx);
      return result.hash;
    }
    throw new WalletError("The wallet couldn't build this payment.");
  },
};

function bufferToBase64(buffer: unknown): string {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer as ArrayBuffer);
  let text = "";
  for (const b of bytes) text += String.fromCharCode(b);
  return btoa(text);
}
