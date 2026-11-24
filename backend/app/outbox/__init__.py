"""The transactional outbox.

A change and its follow-up commit together: `OutboxWriter.add()` writes an event in
the caller's transaction, and the dispatcher runs the registered handler afterwards.

Lifecycle of a row:
  pending    processed_at and failed_at NULL; picked up once available_at <= now()
  processed  handler succeeded; processed_at set in the same transaction as its writes
  retrying   handler failed; attempts + 1, last_error, available_at pushed back (5 s × 2^(n−1), max 1 h)
  failed     attempts reached `outbox.max_attempts`; failed_at set; admins alerted;
             `python -m app.cli outbox retry <id>` puts it back to pending
Processed rows older than `outbox.retention_days` are deleted by `outbox.cleanup`.

Delivery is at least once, so handlers must be idempotent.
"""

from app.outbox.registry import OutboxHandler, outbox_handler
from app.outbox.writer import OutboxWriter

__all__ = ["OutboxHandler", "OutboxWriter", "outbox_handler"]
