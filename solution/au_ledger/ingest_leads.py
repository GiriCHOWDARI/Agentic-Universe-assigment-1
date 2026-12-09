"""Lead ingestion: header matching, validation, normalisation, rejection, merge."""
from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

from . import db
from .crypto import KeyRing
from .normalize import normalize_header, normalize_field
from .schema_loader import WorkflowSchema


def _is_blank_row(row: list[str]) -> bool:
    return all(not cell or not cell.strip() for cell in row)


def _row_values_by_field(header: list[str], row: list[str], schema: WorkflowSchema) -> dict[str, str]:
    """Map a raw CSV row to {field_name: trimmed_raw_value} for recognised columns.

    Unrecognised columns are ignored. If two columns alias to the same field,
    the first one (in header order) wins.
    """
    lookup = schema.header_lookup()
    out: dict[str, str] = {}
    for col_name, cell in zip(header, row):
        field = lookup.get(normalize_header(col_name))
        if field is None:
            continue
        if field.name in out:
            continue
        value = (cell or "").strip()
        if value:
            out[field.name] = value
    return out


def ingest_lead_file(
    conn: sqlite3.Connection,
    keyring: KeyRing,
    schema: WorkflowSchema,
    path: Path,
) -> None:
    batch_id = path.stem
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            return  # empty file

        row_number = 0
        for row in reader:
            if _is_blank_row(row):
                continue
            row_number += 1
            db.bump(conn, "lead_rows_total")
            _process_lead_row(conn, keyring, schema, batch_id, row_number, header, row)


def _process_lead_row(
    conn: sqlite3.Connection,
    keyring: KeyRing,
    schema: WorkflowSchema,
    batch_id: str,
    row_number: int,
    header: list[str],
    row: list[str],
) -> None:
    values = _row_values_by_field(header, row, schema)

    normalized: dict[str, object] = {}
    warnings = 0
    for field in schema.fields:
        raw = values.get(field.name)

        if raw is None:
            if field.required:
                _reject(conn, schema.workflow_id, batch_id, row_number, f"missing_required:{field.name}")
                return
            continue

        if field.type == "phone":
            canon = normalize_field("phone", raw)
            if canon is None:
                _reject(conn, schema.workflow_id, batch_id, row_number, "invalid_phone")
                return
            normalized[field.name] = canon
            continue

        value = normalize_field(field.type, raw, field.values)
        if value is None:
            # Present but invalid. Only non-required fields reach this branch
            # for the two schemas we're given (string/phone never land here).
            warnings += 1
            continue
        normalized[field.name] = value

    db.bump(conn, "field_warnings", warnings)
    _upsert_lead(conn, keyring, schema, batch_id, normalized)


def _reject(conn: sqlite3.Connection, workflow_id: str, batch_id: str, row_number: int, reason: str) -> None:
    conn.execute(
        "INSERT INTO rejections (workflow_id, batch_id, row_number, reason) VALUES (?, ?, ?, ?)",
        (workflow_id, batch_id, row_number, reason),
    )
    db.bump(conn, "lead_rows_rejected")


def _upsert_lead(
    conn: sqlite3.Connection,
    keyring: KeyRing,
    schema: WorkflowSchema,
    batch_id: str,
    normalized: dict[str, object],
) -> None:
    ref_field = schema.reference_field.name
    phone = normalized["phone"]
    name = normalized.get("customer_name")
    phone_hash = keyring.phone_hash(phone)

    extra = {
        f.name: normalized[f.name]
        for f in schema.fields
        if f.name not in ("phone", "customer_name") and f.name in normalized
    }

    row = conn.execute(
        "SELECT id, fields_json FROM leads WHERE workflow_id = ? AND phone_hash = ?",
        (schema.workflow_id, phone_hash),
    ).fetchone()

    if row is None:
        fields_json = _apply_defaults(schema, extra)
        conn.execute(
            """INSERT INTO leads
               (workflow_id, phone_hash, phone_last4, phone_enc, name_enc, external_ref, batch_id, fields_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                schema.workflow_id,
                phone_hash,
                phone[-4:],
                keyring.encrypt(phone),
                keyring.encrypt(name) if name else None,
                fields_json.get(ref_field),
                batch_id,
                json.dumps(fields_json, ensure_ascii=False),
            ),
        )
    else:
        lead_id, existing_json = row
        current = json.loads(existing_json)
        current.update(extra)  # last write wins; `extra` only has non-null values
        current = _apply_defaults(schema, current)
        updates = ["fields_json = ?", "external_ref = ?"]
        params: list[object] = [json.dumps(current, ensure_ascii=False), current.get(ref_field)]
        if name:
            updates.append("name_enc = ?")
            params.append(keyring.encrypt(name))
        params.append(lead_id)
        conn.execute(f"UPDATE leads SET {', '.join(updates)} WHERE id = ?", params)
        db.bump(conn, "duplicate_lead_rows_merged")


def _apply_defaults(schema: WorkflowSchema, fields: dict[str, object]) -> dict[str, object]:
    out = dict(fields)
    for f in schema.fields:
        if f.name in ("phone", "customer_name"):
            continue
        if out.get(f.name) is None and f.default is not None:
            out[f.name] = f.default
    return out
