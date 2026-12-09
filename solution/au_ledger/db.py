"""SQLite schema and connection helper.

SQLite was chosen over Postgres for this submission purely so `report --out`
runs with zero external services from a clean clone (see SUBMISSION.md for
the trade-off). Every statement here is plain SQL; the schema would port to
Postgres with only the AUTOINCREMENT/INTEGER PRIMARY KEY spelling changing.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ingested_lead_files (
    file_path   TEXT PRIMARY KEY,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingested_event_files (
    file_path   TEXT PRIMARY KEY,
    ingested_at TEXT NOT NULL
);

-- One row per lead identity (workflow_id, phone_hash). PII (name, phone) is
-- never stored in plaintext: phone_hash is a one-way HMAC used for matching,
-- phone_enc/name_enc are symmetrically encrypted (see crypto.py), and
-- phone_last4 is the only phone fragment kept in the clear (used to build
-- the masked phone in lead_report.csv; four digits alone don't identify
-- someone and the field isn't marked `pii` in the schema).
CREATE TABLE IF NOT EXISTS leads (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id   TEXT NOT NULL,
    phone_hash    TEXT NOT NULL,
    phone_last4   TEXT NOT NULL,
    phone_enc     BLOB NOT NULL,
    name_enc      BLOB,
    external_ref  TEXT,
    batch_id      TEXT NOT NULL,
    fields_json   TEXT NOT NULL DEFAULT '{}',
    UNIQUE (workflow_id, phone_hash)
);
CREATE INDEX IF NOT EXISTS idx_leads_workflow_ref ON leads(workflow_id, external_ref);

-- Append-only interaction ledger. Every accepted (well-formed, non-duplicate)
-- event ever ingested lives here forever, including ones that are currently
-- unlinked (lead_id IS NULL). An override is never merged into or edited the
-- original event: it's just another row.
CREATE TABLE IF NOT EXISTS ledger (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT NOT NULL UNIQUE,
    event_type      TEXT NOT NULL,
    workflow_id     TEXT NOT NULL,
    call_id         TEXT,
    occurred_at_utc TEXT NOT NULL,
    phone_hash      TEXT,
    lead_id         INTEGER,
    payload_json    TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (lead_id) REFERENCES leads(id)
);
CREATE INDEX IF NOT EXISTS idx_ledger_call ON ledger(call_id);
CREATE INDEX IF NOT EXISTS idx_ledger_phone ON ledger(workflow_id, phone_hash);
CREATE INDEX IF NOT EXISTS idx_ledger_lead ON ledger(lead_id);
CREATE INDEX IF NOT EXISTS idx_ledger_unresolved ON ledger(lead_id, phone_hash, call_id);

CREATE TABLE IF NOT EXISTS rejections (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id TEXT NOT NULL,
    batch_id    TEXT NOT NULL,
    row_number  INTEGER NOT NULL,
    reason      TEXT NOT NULL
);

-- Single-row cumulative counters for data_quality.json. Only ever
-- incremented while processing a file for the first time (ingested_*_files
-- gates that), so re-running ingest on an already-seen file is a no-op here
-- too, keeping the pipeline idempotent.
CREATE TABLE IF NOT EXISTS stats (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);
"""

STAT_KEYS = [
    "lead_rows_total",
    "lead_rows_rejected",
    "duplicate_lead_rows_merged",
    "field_warnings",
    "events_total",
    "malformed_events",
    "duplicate_events_dropped",
    "unknown_disposition_events",
]


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    for k in STAT_KEYS:
        conn.execute("INSERT OR IGNORE INTO stats (key, value) VALUES (?, 0)", (k,))
    conn.commit()
    return conn


def bump(conn: sqlite3.Connection, key: str, by: int = 1) -> None:
    if by:
        conn.execute("UPDATE stats SET value = value + ? WHERE key = ?", (by, key))


def get_stats(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT key, value FROM stats").fetchall()
    return {k: v for k, v in rows}


def already_ingested(conn: sqlite3.Connection, table: str, file_path: str) -> bool:
    row = conn.execute(f"SELECT 1 FROM {table} WHERE file_path = ?", (file_path,)).fetchone()
    return row is not None


def mark_ingested(conn: sqlite3.Connection, table: str, file_path: str, when: str) -> None:
    conn.execute(f"INSERT INTO {table} (file_path, ingested_at) VALUES (?, ?)", (file_path, when))
