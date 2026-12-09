"""
Command-line entrypoint.

    python -m au_ledger ingest <drop_dir> [--db PATH]
    python -m au_ledger report --out <dir> [--db PATH]

Run from inside solution/ (see solution/README.md for the exact commands).
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from . import db, linking, report
from .crypto import KeyRing
from .ingest_events import ingest_event_file
from .ingest_leads import ingest_lead_file
from .schema_loader import load_all_schemas, load_dispositions

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = REPO_ROOT / "assignment-a-data" / "schemas"
DEFAULT_DB = Path(__file__).resolve().parents[1] / ".state" / "ledger.db"
DEFAULT_KEYFILE = Path(__file__).resolve().parents[1] / ".state" / "pii.key"


def _discover_lead_files(drop_dir: Path) -> dict[str, list[Path]]:
    """{workflow_id: [csv paths sorted by filename]} under <drop_dir>/leads/."""
    out: dict[str, list[Path]] = {}
    leads_dir = drop_dir / "leads"
    if not leads_dir.is_dir():
        return out
    for wf_dir in sorted(leads_dir.iterdir()):
        if wf_dir.is_dir():
            out[wf_dir.name] = sorted(wf_dir.glob("*.csv"), key=lambda p: p.name)
    return out


def _discover_event_files(drop_dir: Path) -> list[Path]:
    events_dir = drop_dir / "events"
    if not events_dir.is_dir():
        return []
    return sorted(events_dir.glob("*.jsonl"), key=lambda p: p.name)


def cmd_ingest(args: argparse.Namespace) -> None:
    drop_dir = Path(args.drop_dir).resolve()
    conn = db.connect(args.db)
    keyring = KeyRing.load_or_create(args.keyfile)
    schemas = load_all_schemas(SCHEMA_DIR)
    dispositions = load_dispositions(SCHEMA_DIR / "dispositions.csv")
    now = dt.datetime.now(dt.timezone.utc).isoformat()

    lead_files = _discover_lead_files(drop_dir)
    new_lead_files = 0
    for workflow_id, paths in lead_files.items():
        schema = schemas.get(workflow_id)
        if schema is None:
            print(f"warning: no schema for workflow '{workflow_id}', skipping its lead files", file=sys.stderr)
            continue
        for path in paths:
            key = str(path)
            if db.already_ingested(conn, "ingested_lead_files", key):
                continue
            ingest_lead_file(conn, keyring, schema, path)
            db.mark_ingested(conn, "ingested_lead_files", key, now)
            new_lead_files += 1

    event_files = _discover_event_files(drop_dir)
    new_event_files = 0
    for path in event_files:
        key = str(path)
        if db.already_ingested(conn, "ingested_event_files", key):
            continue
        ingest_event_file(conn, keyring, dispositions, path)
        db.mark_ingested(conn, "ingested_event_files", key, now)
        new_event_files += 1

    linking.backfill(conn)
    conn.commit()
    print(f"ingested {new_lead_files} new lead file(s), {new_event_files} new event file(s) from {drop_dir}")


def cmd_report(args: argparse.Namespace) -> None:
    conn = db.connect(args.db)
    dispositions = load_dispositions(SCHEMA_DIR / "dispositions.csv")
    report.generate(conn, dispositions, Path(args.out))
    print(f"wrote reports to {args.out}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="au_ledger")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database path")
    ap.add_argument("--keyfile", type=Path, default=DEFAULT_KEYFILE, help="PII encryption keyfile")
    sub = ap.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Ingest one drop directory (idempotent)")
    p_ingest.add_argument("drop_dir")
    p_ingest.set_defaults(func=cmd_ingest)

    p_report = sub.add_parser("report", help="Write the five report files")
    p_report.add_argument("--out", required=True)
    p_report.set_defaults(func=cmd_report)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
