"""Event ingestion into the append-only interaction ledger.

Linking (resolving `lead_id`) is deliberately *not* attempted inline here —
every accepted event is inserted with `lead_id = NULL` and `linking.backfill()`
is run once after all new files in an `ingest` invocation are loaded. That
keeps this module simple and makes the "events can arrive before their lead"
requirement free: a backfill pass after loading leads re-resolves old
orphans exactly the same way a backfill after loading events does.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Optional

from . import db
from .crypto import KeyRing
from .normalize import normalize_phone
from .schema_loader import Disposition
from .timeutil import parse_occurred_at, to_utc_iso

DISPOSITION_EVENT_TYPES = {"disposition.set", "disposition.override"}


def ingest_event_file(
    conn: sqlite3.Connection,
    keyring: KeyRing,
    dispositions: dict[tuple[str, str], Disposition],
    path: Path,
) -> None:
    with path.open(encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line:
                continue
            db.bump(conn, "events_total")
            _process_event_line(conn, keyring, dispositions, line)


def _process_event_line(
    conn: sqlite3.Connection,
    keyring: KeyRing,
    dispositions: dict[tuple[str, str], Disposition],
    line: str,
) -> None:
    try:
        data = json.loads(line)
        event_id = data["event_id"]
        if not event_id:
            raise ValueError("empty event_id")
        occurred_at = parse_occurred_at(data["occurred_at"])
    except Exception:
        db.bump(conn, "malformed_events")
        return

    event_type = data.get("event_type", "")
    workflow_id = data.get("workflow_id", "")
    call_id = data.get("call_id")
    payload = data.get("payload") or {}
    raw_phone = data.get("phone")

    phone_hash: Optional[str] = None
    if raw_phone:
        canon = normalize_phone(raw_phone)
        phone_hash = keyring.phone_hash(canon if canon else f"invalid:{raw_phone}")

    cur = conn.execute(
        """INSERT OR IGNORE INTO ledger
           (event_id, event_type, workflow_id, call_id, occurred_at_utc, phone_hash, lead_id, payload_json)
           VALUES (?, ?, ?, ?, ?, ?, NULL, ?)""",
        (event_id, event_type, workflow_id, call_id, to_utc_iso(occurred_at), phone_hash,
         json.dumps(payload, ensure_ascii=False)),
    )
    if cur.rowcount == 0:
        db.bump(conn, "duplicate_events_dropped")
        return

    if event_type in DISPOSITION_EVENT_TYPES:
        code = payload.get("disposition_code")
        if (workflow_id, code) not in dispositions:
            db.bump(conn, "unknown_disposition_events")
