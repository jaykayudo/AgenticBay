"""The indexer process (D-51): watch our addresses on each chain, store every
deposit once in `chain_deposits`, and hand it to the matcher through the outbox.

Run with `uv run python -m app.indexers` (the `indexers` compose service).
"""
