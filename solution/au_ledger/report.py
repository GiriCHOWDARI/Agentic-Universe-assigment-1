"""Builds the five report files from the current state of the database."""
from __future__ import annotations

import csv
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import db
from .schema_loader import Disposition
from .timeutil import from_utc_iso, ist_date, ist_iso

BUCKETS = ["yet_to_reach_out", "in_progress_telephony_failed", "in_progress_dialed", "completed"]


@dataclass
class Call:
    call_id: str
    initiated_at: object  # datetime (UTC, aware)
    connected: bool = False
    telephony_failed: bool = False
    latest_set: Optional[tuple] = None       # (occurred_at, code)
    latest_override: Optional[tuple] = None  # (occurred_at, code)

    def effective_disposition(self) -> Optional[str]:
        if self.latest_override is not None:
            return self.latest_override[1]
        if self.latest_set is not None:
            return self.latest_set[1]
        return None


@dataclass
class LeadFacts:
    lead_id: int
    workflow_id: str
    external_ref: str
    batch_id: str
    phone_last4: str
    calls: list = field(default_factory=list)

    def bucket(self, dispositions: dict[tuple[str, str], Disposition]) -> str:
        if not self.calls:
            return "yet_to_reach_out"
        for c in self.calls:
            code = c.effective_disposition()
            if code and dispositions[(self.workflow_id, code)].is_terminal:
                return "completed"
        if all(c.telephony_failed for c in self.calls):
            return "in_progress_telephony_failed"
        return "in_progress_dialed"

    def total_calls(self) -> int:
        return len(self.calls)

    def connected_calls(self) -> int:
        return sum(1 for c in self.calls if c.connected)

    def last_call_at(self):
        if not self.calls:
            return None
        return max(c.initiated_at for c in self.calls)

    def current_disposition(self, dispositions) -> Optional[str]:
        with_disp = [c for c in self.calls if c.effective_disposition()]
        if not with_disp:
            return None
        latest = max(with_disp, key=lambda c: c.initiated_at)
        return latest.effective_disposition()

    def ever_success(self, dispositions) -> bool:
        for c in self.calls:
            code = c.effective_disposition()
            if code and dispositions[(self.workflow_id, code)].is_success:
                return True
        return False


def _load_leads(conn: sqlite3.Connection) -> dict[int, LeadFacts]:
    leads: dict[int, LeadFacts] = {}
    for row in conn.execute(
        "SELECT id, workflow_id, external_ref, batch_id, phone_last4 FROM leads"
    ):
        lead_id, workflow_id, external_ref, batch_id, phone_last4 = row
        leads[lead_id] = LeadFacts(lead_id, workflow_id, external_ref or "", batch_id, phone_last4)
    return leads


def _build_calls(conn: sqlite3.Connection, leads: dict[int, LeadFacts],
                  dispositions: dict[tuple[str, str], Disposition]) -> None:
    raw: dict[tuple[int, str], dict] = {}  # (lead_id, call_id) -> accumulator
    rows = conn.execute(
        """SELECT lead_id, call_id, event_type, occurred_at_utc, payload_json
           FROM ledger WHERE lead_id IS NOT NULL AND call_id IS NOT NULL
           ORDER BY lead_id, call_id, occurred_at_utc"""
    )
    for lead_id, call_id, event_type, occurred_at_raw, payload_raw in rows:
        key = (lead_id, call_id)
        acc = raw.setdefault(key, {
            "has_initiated": False, "initiated_at": None,
            "connected": False, "telephony_failed": False,
            "sets": [], "overrides": [],
        })
        occurred_at = from_utc_iso(occurred_at_raw)
        if event_type == "call.initiated":
            acc["has_initiated"] = True
            acc["initiated_at"] = occurred_at
        elif event_type == "call.connected":
            acc["connected"] = True
        elif event_type == "call.telephony_failed":
            acc["telephony_failed"] = True
        elif event_type in ("disposition.set", "disposition.override"):
            payload = json.loads(payload_raw)
            code = payload.get("disposition_code")
            lead = leads[lead_id]
            if (lead.workflow_id, code) in dispositions:
                bucket_key = "overrides" if event_type == "disposition.override" else "sets"
                acc[bucket_key].append((occurred_at, code))

    for (lead_id, call_id), acc in raw.items():
        if not acc["has_initiated"]:
            continue  # a "call" only exists once call.initiated is present
        call = Call(call_id=call_id, initiated_at=acc["initiated_at"],
                    connected=acc["connected"], telephony_failed=acc["telephony_failed"])
        if acc["sets"]:
            call.latest_set = max(acc["sets"], key=lambda t: t[0])
        if acc["overrides"]:
            call.latest_override = max(acc["overrides"], key=lambda t: t[0])
        leads[lead_id].calls.append(call)


def generate(conn: sqlite3.Connection, dispositions: dict[tuple[str, str], Disposition], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    leads = _load_leads(conn)
    _build_calls(conn, leads, dispositions)

    _write_batch_summary(leads, dispositions, out_dir / "batch_summary.csv")
    _write_daily_overview(leads, dispositions, out_dir / "daily_overview.csv")
    _write_lead_report(leads, dispositions, out_dir / "lead_report.csv")
    _write_rejections(conn, out_dir / "rejections.csv")
    _write_data_quality(conn, out_dir / "data_quality.json")


def _write_batch_summary(leads, dispositions, path: Path) -> None:
    agg: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {b: 0 for b in BUCKETS})
    totals: dict[tuple[str, str], int] = defaultdict(int)
    for lead in leads.values():
        key = (lead.workflow_id, lead.batch_id)
        totals[key] += 1
        agg[key][lead.bucket(dispositions)] += 1

    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["workflow_id", "batch_id", "total_leads", "yet_to_reach_out",
                    "in_progress_telephony_failed", "in_progress_dialed", "completed"])
        for key in sorted(totals.keys()):
            workflow_id, batch_id = key
            b = agg[key]
            w.writerow([workflow_id, batch_id, totals[key], b["yet_to_reach_out"],
                        b["in_progress_telephony_failed"], b["in_progress_dialed"], b["completed"]])


def _write_daily_overview(leads, dispositions, path: Path) -> None:
    agg: dict[tuple[str, str], dict] = defaultdict(lambda: {"total": 0, "connected": 0, "success_leads": set()})
    for lead in leads.values():
        for call in lead.calls:
            date = ist_date(call.initiated_at)
            key = (lead.workflow_id, date)
            agg[key]["total"] += 1
            if call.connected:
                agg[key]["connected"] += 1
            code = call.effective_disposition()
            if code and dispositions[(lead.workflow_id, code)].is_success:
                agg[key]["success_leads"].add(lead.lead_id)

    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["workflow_id", "date", "total_calls", "connected_calls",
                    "connectivity_rate", "success_leads"])
        for key in sorted(agg.keys()):
            workflow_id, date = key
            d = agg[key]
            rate = d["connected"] / d["total"] if d["total"] else 0.0
            w.writerow([workflow_id, date, d["total"], d["connected"],
                        f"{rate:.4f}", len(d["success_leads"])])


def _write_lead_report(leads, dispositions, path: Path) -> None:
    rows = sorted(leads.values(), key=lambda l: (l.workflow_id, l.external_ref))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["workflow_id", "external_ref", "batch_id", "phone_masked", "bucket",
                    "total_calls", "connected_calls", "last_call_at", "current_disposition",
                    "ever_success"])
        for lead in rows:
            last_call = lead.last_call_at()
            w.writerow([
                lead.workflow_id,
                lead.external_ref,
                lead.batch_id,
                f"+91******{lead.phone_last4}",
                lead.bucket(dispositions),
                lead.total_calls(),
                lead.connected_calls(),
                ist_iso(last_call) if last_call else "",
                lead.current_disposition(dispositions) or "",
                "true" if lead.ever_success(dispositions) else "false",
            ])


def _write_rejections(conn: sqlite3.Connection, path: Path) -> None:
    rows = conn.execute(
        """SELECT workflow_id, batch_id, row_number, reason FROM rejections
           ORDER BY workflow_id, batch_id, row_number"""
    ).fetchall()
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["workflow_id", "batch_id", "row_number", "reason"])
        for row in rows:
            w.writerow(row)


def _write_data_quality(conn: sqlite3.Connection, path: Path) -> None:
    stats = db.get_stats(conn)
    rejections_by_reason: dict[str, int] = {}
    for reason, count in conn.execute("SELECT reason, COUNT(*) FROM rejections GROUP BY reason"):
        rejections_by_reason[reason] = count
    orphan_events = conn.execute("SELECT COUNT(*) FROM ledger WHERE lead_id IS NULL").fetchone()[0]

    payload = {
        "lead_rows_total": stats["lead_rows_total"],
        "lead_rows_rejected": stats["lead_rows_rejected"],
        "rejections_by_reason": rejections_by_reason,
        "duplicate_lead_rows_merged": stats["duplicate_lead_rows_merged"],
        "field_warnings": stats["field_warnings"],
        "events_total": stats["events_total"],
        "malformed_events": stats["malformed_events"],
        "duplicate_events_dropped": stats["duplicate_events_dropped"],
        "orphan_events": orphan_events,
        "unknown_disposition_events": stats["unknown_disposition_events"],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
