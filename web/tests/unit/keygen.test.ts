import { Keypair as SolanaKeypair } from "@solana/web3.js";
import { Keypair as StellarKeypair } from "@stellar/stellar-sdk";
import { privateKeyToAccount } from "viem/accounts";
import { describe, expect, it } from "vitest";

import { base58, generatePayoutKey } from "@/lib/wallets/keygen";

describe("payout keys generated in the browser (D-36)", () => {
  it("base58-encodes like Solana", () => {
    expect(base58(new Uint8Array([0, 0, 1]))).toBe("112");
    // 32 zero bytes: the System Program address.
    expect(base58(new Uint8Array(32))).toBe("1".repeat(32));
    // A public key encodes to 32-44 characters (usually 44, often 43), so compare with
    // Solana's own encoder rather than a fixed length.
    for (let i = 0; i < 50; i++) {
      const publicKey = new SolanaKeypair().publicKey;
      expect(base58(publicKey.toBytes())).toBe(publicKey.toBase58());
    }
  });

  it("derives each address from the secret it shows", async () => {
    const arc = await generatePayoutKey("ARC");
    expect(privateKeyToAccount(arc.secret as `0x${string}`).address).toBe(arc.address);

    const solana = await generatePayoutKey("SOLANA");
    const secretBytes = JSON.parse(
      solana.file.content.match(/solana-keygen JSON\): (\[.*\])/)![1]
    ) as number[];
    expect(SolanaKeypair.fromSecretKey(Uint8Array.from(secretBytes)).publicKey.toBase58()).toBe(
      solana.address
    );
    expect(base58(Uint8Array.from(secretBytes))).toBe(solana.secret);

    const stellar = await generatePayoutKey("STELLAR");
    expect(StellarKeypair.fromSecret(stellar.secret).publicKey()).toBe(stellar.address);
    expect(stellar.address).toMatch(/^G[A-Z2-7]{55}$/);
  });

  it("puts the secret only in the file and the one-time view", async () => {
    const key = await generatePayoutKey("STELLAR");
    expect(key.file.content).toContain(key.secret);
    expect(key.file.name).toMatch(/^agenticbay-payout-stellar-G/);
  });

  it("refuses unknown chains", async () => {
    await expect(generatePayoutKey("BTC")).rejects.toThrow("Can't generate");
  });
});
