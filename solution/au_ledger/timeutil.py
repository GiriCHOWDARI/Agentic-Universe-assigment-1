"""Timestamp parsing/formatting. Naive timestamps are IST per the spec."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def parse_occurred_at(raw: str) -> datetime:
    """Parse any of the three event timestamp forms into an aware UTC datetime."""
    s = raw.strip()
    if s.endswith("Z"):
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if "T" in s and ("+" in s[10:] or "-" in s[10:]):
        return datetime.fromisoformat(s).astimezone(timezone.utc)
    # naive => IST
    dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    return dt.replace(tzinfo=IST).astimezone(timezone.utc)


def to_utc_iso(dt: datetime) -> str:
    """Canonical storage form: UTC, second precision, explicit offset."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def from_utc_iso(raw: str) -> datetime:
    return datetime.fromisoformat(raw)


def ist_date(dt: datetime) -> str:
    """IST calendar date (YYYY-MM-DD) for an aware datetime."""
    return dt.astimezone(IST).strftime("%Y-%m-%d")


def ist_iso(dt: datetime) -> str:
    """ISO-8601 in IST with explicit +05:30 offset, e.g. 2026-10-14T17:55:24+05:30."""
    local = dt.astimezone(IST)
    return local.strftime("%Y-%m-%dT%H:%M:%S+05:30")
