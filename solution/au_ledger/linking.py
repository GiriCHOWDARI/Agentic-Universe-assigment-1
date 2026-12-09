"""Resolves ledger rows to leads after any new leads or events are ingested.

Two passes, in order:
1. Phone-linkable events (everything except disposition.override) resolve
   directly against `leads` by (workflow_id, phone_hash).
2. `disposition.override` events (no phone, only call_id) resolve through any
   sibling ledger row for the same call_id that already has a lead_id —
   necessarily set by pass 1 for that call, if it's resolvable at all.

Both are plain SQL UPDATEs over the whole table, so running this after every
`ingest` is correct regardless of what arrived in which drop: a lead that
shows up in drop_2 retroactively resolves events that were orphaned after
drop_1.
"""
from __future__ import annotations

import sqlite3

_RESOLVE_BY_PHONE = """
UPDATE ledger
SET lead_id = (
    SELECT l.id FROM leads l
    WHERE l.workflow_id = ledger.workflow_id AND l.phone_hash = ledger.phone_hash
)
WHERE lead_id IS NULL
  AND phone_hash IS NOT NULL
  AND EXISTS (
      SELECT 1 FROM leads l
      WHERE l.workflow_id = ledger.workflow_id AND l.phone_hash = ledger.phone_hash
  )
"""

_RESOLVE_BY_CALL_ID = """
UPDATE ledger
SET lead_id = (
    SELECT l2.lead_id FROM ledger l2
    WHERE l2.call_id = ledger.call_id AND l2.lead_id IS NOT NULL
    LIMIT 1
)
WHERE lead_id IS NULL
  AND call_id IS NOT NULL
  AND EXISTS (
      SELECT 1 FROM ledger l2
      WHERE l2.call_id = ledger.call_id AND l2.lead_id IS NOT NULL
  )
"""


def backfill(conn: sqlite3.Connection) -> None:
    conn.execute(_RESOLVE_BY_PHONE)
    conn.execute(_RESOLVE_BY_CALL_ID)
