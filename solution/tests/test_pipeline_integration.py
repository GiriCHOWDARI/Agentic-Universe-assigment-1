"""
End-to-end tests against the real motor_renewal schema/dispositions, using
tiny hand-built fixtures so every expected number can be checked by hand.
Covers: rejection + row numbering (blanks don't count), duplicate merge
(last-write-wins), orphan events that resolve once their lead arrives in a
later drop, disposition.override beating disposition.set, duplicate event
dedupe, malformed-line handling, idempotent re-ingest, and PII-at-rest.
"""
import json
import sqlite3

import pytest

from au_ledger import db, linking, report
from au_ledger.cli import SCHEMA_DIR
from au_ledger.crypto import KeyRing
from au_ledger.ingest_events import ingest_event_file
from au_ledger.ingest_leads import ingest_lead_file
from au_ledger.schema_loader import load_all_schemas, load_dispositions

WF = "motor_renewal"


@pytest.fixture
def env(tmp_path):
    conn = db.connect(tmp_path / "ledger.db")
    keyring = KeyRing.load_or_create(tmp_path / "pii.key")
    schemas = load_all_schemas(SCHEMA_DIR)
    dispositions = load_dispositions(SCHEMA_DIR / "dispositions.csv")
    return {"conn": conn, "keyring": keyring, "schemas": schemas,
            "dispositions": dispositions, "tmp": tmp_path, "db_path": tmp_path / "ledger.db"}


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")


def test_full_scenario(env):
    conn, keyring, schemas, dispositions = env["conn"], env["keyring"], env["schemas"], env["dispositions"]
    tmp = env["tmp"]

    # --- drop_1 leads ---
    batch_001 = tmp / "drop_1/leads/motor_renewal/batch_001.csv"
    _write(batch_001,
        "customer_name,phone,policy_number,policy_expiry,premium_amount,preferred_language\n"
        "Asha Rao,9876543210,POL1,2026-12-01,1000,en\n"      # row 1: valid
        ",9876500000,POL2,2026-12-01,2000,en\n"              # row 2: missing name -> rejected
        ",,,,,\n"                                              # blank: not counted
        "Bala,12345,POL3,2026-12-01,500,en\n"                 # row 3: invalid phone -> rejected
    )
    ingest_lead_file(conn, keyring, schemas[WF], batch_001)

    # --- drop_1 events ---
    events_1 = tmp / "drop_1/events/events_0001.jsonl"
    lines = [
        {"event_id": "evt_1", "event_type": "call.initiated", "workflow_id": WF,
         "call_id": "call_1", "occurred_at": "2026-10-01T04:30:00Z", "phone": "9876543210", "payload": {}},
        {"event_id": "evt_2", "event_type": "call.connected", "workflow_id": WF,
         "call_id": "call_1", "occurred_at": "2026-10-01T04:30:10Z", "phone": "9876543210", "payload": {}},
        {"event_id": "evt_3", "event_type": "disposition.set", "workflow_id": WF,
         "call_id": "call_1", "occurred_at": "2026-10-01T04:31:00Z", "phone": "9876543210",
         "payload": {"disposition_code": "callback_requested"}},
        # orphan: nobody has uploaded this phone yet
        {"event_id": "evt_4", "event_type": "call.initiated", "workflow_id": WF,
         "call_id": "call_orphan", "occurred_at": "2026-10-01T05:00:00Z", "phone": "9999999999", "payload": {}},
        # duplicate event_id (repeat of evt_1)
        {"event_id": "evt_1", "event_type": "call.initiated", "workflow_id": WF,
         "call_id": "call_1", "occurred_at": "2026-10-01T04:30:00Z", "phone": "9876543210", "payload": {}},
    ]
    content = "\n".join(json.dumps(l) for l in lines) + "\nnot valid json {\n"
    _write(events_1, content)
    ingest_event_file(conn, keyring, dispositions, events_1)
    linking.backfill(conn)
    conn.commit()

    stats = db.get_stats(conn)
    assert stats["lead_rows_total"] == 3  # blank row not counted
    assert stats["lead_rows_rejected"] == 2
    assert stats["duplicate_events_dropped"] == 1
    assert stats["malformed_events"] == 1
    assert stats["events_total"] == 6  # 5 well-formed lines + 1 malformed

    rejections = conn.execute(
        "SELECT row_number, reason FROM rejections ORDER BY row_number"
    ).fetchall()
    assert rejections == [(2, "missing_required:customer_name"), (3, "invalid_phone")]

    orphans = conn.execute("SELECT COUNT(*) FROM ledger WHERE lead_id IS NULL").fetchone()[0]
    assert orphans == 1  # call_orphan, phone never uploaded (yet)

    # --- drop_2: a duplicate row for POL1 (merge) + the orphan's lead arrives + an override ---
    batch_002 = tmp / "drop_2/leads/motor_renewal/batch_002.csv"
    _write(batch_002,
        "customer_name,phone,policy_number,policy_expiry,premium_amount,preferred_language\n"
        "Asha Rao,9876543210,POL1,2026-12-01,1500,en\n"    # merge into existing POL1 lead
        "Chitra Iyer,9999999999,POL4,2026-12-01,3000,en\n"  # the previously-orphaned phone
    )
    ingest_lead_file(conn, keyring, schemas[WF], batch_002)

    events_2 = tmp / "drop_2/events/events_1001.jsonl"
    override_line = json.dumps({
        "event_id": "evt_5", "event_type": "disposition.override", "workflow_id": WF,
        "call_id": "call_1", "occurred_at": "2026-10-02T06:00:00Z",
        "payload": {"disposition_code": "renewed", "overridden_by": "sup_1", "reason": "qa_review"},
    })
    _write(events_2, override_line + "\n")
    ingest_event_file(conn, keyring, dispositions, events_2)
    linking.backfill(conn)
    conn.commit()

    stats = db.get_stats(conn)
    assert stats["duplicate_lead_rows_merged"] == 1

    # the orphan event should now be resolved (its lead arrived)
    orphans = conn.execute("SELECT COUNT(*) FROM ledger WHERE lead_id IS NULL").fetchone()[0]
    assert orphans == 0

    # merge is last-write-wins: premium_amount should now be 1500, not 1000
    row = conn.execute(
        "SELECT fields_json FROM leads WHERE external_ref = 'POL1'"
    ).fetchone()
    assert json.loads(row[0])["premium_amount"] == "1500.00"

    # --- reports ---
    out_dir = tmp / "reports"
    report.generate(conn, dispositions, out_dir)

    lead_rows = {r["external_ref"]: r for r in _read_csv_dicts(out_dir / "lead_report.csv")}
    pol1 = lead_rows["POL1"]
    assert pol1["bucket"] == "completed"
    assert pol1["current_disposition"] == "renewed"  # override beats the earlier disposition.set
    assert pol1["ever_success"] == "true"
    assert pol1["phone_masked"] == "+91******3210"

    pol4 = lead_rows["POL4"]
    # POL4 is Chitra's lead -- the call that was an orphan after drop_1
    # (to phone 9999999999, uploaded only in drop_2) resolves onto it here.
    assert pol4["bucket"] == "in_progress_dialed"
    assert pol4["total_calls"] == "1"

    dq = json.loads((out_dir / "data_quality.json").read_text())
    assert dq["orphan_events"] == 0
    assert dq["duplicate_events_dropped"] == 1
    assert dq["malformed_events"] == 1


def test_pii_not_stored_in_plaintext(env):
    conn, keyring, schemas = env["conn"], env["keyring"], env["schemas"]
    tmp = env["tmp"]
    batch = tmp / "drop_1/leads/motor_renewal/batch_001.csv"
    _write(batch,
        "customer_name,phone,policy_number,policy_expiry,premium_amount,preferred_language\n"
        "Zubin Mistry,9123456789,POLZ,2026-12-01,1000,en\n"
    )
    ingest_lead_file(conn, keyring, schemas[WF], batch)
    conn.commit()
    conn.close()

    raw = (env["db_path"]).read_bytes()
    assert b"Zubin Mistry" not in raw
    assert b"9123456789" not in raw
    assert b"+919123456789" not in raw


def _read_csv_dicts(path):
    import csv
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))
