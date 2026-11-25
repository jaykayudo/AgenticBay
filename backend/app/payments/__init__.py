"""The chain layer (Phase 6): every money feature goes through it.

- `core`       provider-neutral types, money, interfaces, escrow strategies, the gateway facade
- `keys`       the key manager (D-58)
- `custody`    custody wallets, escrow and platform wallets
- `providers`  Circle and the simulated provider (D-09, D-59); nothing outside imports them
- `chains`     Arc, Solana and Stellar configs per network mode
- `registry`   `get_gateway(chain)` for the deployment's mode, with the mode safety checks
- `payout`     agents' external payout addresses and payable chains (D-36, D-45)

Amounts are integers of base units (`Money`), never floats (D-07).
"""
