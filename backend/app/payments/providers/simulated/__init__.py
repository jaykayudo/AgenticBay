"""The simulated provider (D-59): every chain in DEMO, Arc and Solana in LOCAL.

Balances and transfers live in `sim_balances` and `sim_transfers`; addresses are
real keypairs from the key manager in each chain's format, so the signing path
runs. Never available in TESTNET or MAINNET (the registry refuses it).
"""
