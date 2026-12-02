/**
 * Payout addresses generated in the browser (D-36): a fresh key pair from the chain's
 * own SDK (secp256k1 on Arc, ed25519 on Solana and Stellar). The secret is shown to
 * the owner once and offered as a file; it is never stored or sent: only the address
 * goes to the backend.
 */

export type GeneratedKey = {
  chain: string;
  address: string;
  /** In the format the chain's wallets import */
  secret: string;
  secretLabel: string;
  /** What the downloaded file contains */
  file: { name: string; content: string };
};

const BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

/** Bitcoin-alphabet base58 (Solana keys and addresses). */
export function base58(bytes: Uint8Array): string {
  let value = BigInt(0);
  for (const byte of bytes) value = value * BigInt(256) + BigInt(byte);
  let out = "";
  while (value > BigInt(0)) {
    out = BASE58[Number(value % BigInt(58))] + out;
    value /= BigInt(58);
  }
  for (const byte of bytes) {
    if (byte !== 0) break;
    out = "1" + out;
  }
  return out;
}

function fileFor(chain: string, address: string, lines: string[]): GeneratedKey["file"] {
  return {
    name: `agenticbay-payout-${chain.toLowerCase()}-${address.slice(0, 8)}.txt`,
    content: [
      `Agentic Bay payout key (${chain})`,
      `Address: ${address}`,
      ...lines,
      "",
      "Keep this file offline. Anyone with the secret can spend what's paid to this address.",
      "",
    ].join("\n"),
  };
}

export async function generatePayoutKey(chain: string): Promise<GeneratedKey> {
  switch (chain) {
    case "ARC": {
      const { generatePrivateKey, privateKeyToAccount } = await import("viem/accounts");
      const secret = generatePrivateKey();
      const address = privateKeyToAccount(secret).address;
      return {
        chain,
        address,
        secret,
        secretLabel: "Private key (hex)",
        file: fileFor(chain, address, [`Private key: ${secret}`]),
      };
    }
    case "SOLANA": {
      const { Keypair } = await import("@solana/web3.js");
      const pair = Keypair.generate();
      const address = pair.publicKey.toBase58();
      const secret = base58(pair.secretKey);
      return {
        chain,
        address,
        secret,
        secretLabel: "Private key (base58, as Phantom and Solflare import it)",
        file: fileFor(chain, address, [
          `Private key (base58): ${secret}`,
          `Keypair file (solana-keygen JSON): ${JSON.stringify(Array.from(pair.secretKey))}`,
        ]),
      };
    }
    case "STELLAR": {
      const { Keypair } = await import("@stellar/stellar-sdk");
      const pair = Keypair.random();
      const address = pair.publicKey();
      const secret = pair.secret();
      return {
        chain,
        address,
        secret,
        secretLabel: "Secret key (S…)",
        file: fileFor(chain, address, [
          `Secret key: ${secret}`,
          "Before it can receive USDC, fund it with XLM and add a USDC trustline.",
        ]),
      };
    }
    default:
      throw new Error(`Can't generate a key for ${chain}.`);
  }
}

/** Offer the key file as a download (nothing leaves the browser). */
export function downloadKeyFile(file: GeneratedKey["file"]): void {
  const url = URL.createObjectURL(new Blob([file.content], { type: "text/plain" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = file.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
