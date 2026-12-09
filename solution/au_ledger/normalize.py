"""
Field-level normalisation for lead values, per assignment-a-data/README.md.

Every function here is pure (no I/O, no DB) so it's cheap to unit-test against
the spec's exact rules. `normalize_field` is the dispatcher the ingest step
calls; everything else is a helper it uses.
"""
from __future__ import annotations

import calendar
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional


class FieldInvalid(Exception):
    """Raised when a value cannot be normalised for its declared type."""


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}


def normalize_header(raw: str) -> str:
    """Lower-case, trim, collapse runs of '_'/whitespace to a single space."""
    s = raw.strip().lower()
    s = re.sub(r"[_\s]+", " ", s)
    return s.strip()


def normalize_phone(raw: str) -> Optional[str]:
    """Return '+91XXXXXXXXXX' or None if the value isn't a valid Indian mobile."""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    return None


def normalize_date(raw: str) -> Optional[date]:
    """Accept YYYY-MM-DD, DD/MM/YYYY, DD-MM-YYYY, DD-Mon-YYYY (day-first)."""
    s = raw.strip()

    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return _mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        return _mk_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})-(\d{4})", s)
    if m:
        return _mk_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    m = re.fullmatch(r"(\d{1,2})-([A-Za-z]{3,})-(\d{4})", s)
    if m:
        mon = _MONTHS.get(m.group(2).lower()[:3])
        if mon is None:
            return None
        return _mk_date(int(m.group(3)), mon, int(m.group(1)))

    return None


def _mk_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None  # impossible date, e.g. 31/02


def normalize_decimal(raw: str) -> Optional[Decimal]:
    """Accept an optional currency prefix and thousands commas; must be >= 0."""
    s = raw.strip()
    s = re.sub(r"^(?:₹|rs\.?|inr)\s*", "", s, flags=re.IGNORECASE)
    s = s.replace(",", "").strip()
    if not s:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if d < 0:
        return None
    return d.quantize(Decimal("0.01"))


def normalize_enum(raw: str, values: list[str]) -> Optional[str]:
    s = raw.strip().lower()
    lowered = {v.lower(): v for v in values}
    if s in lowered:
        return lowered[s]
    return None


def normalize_field(field_type: str, raw: str, values: Optional[list[str]] = None):
    """Dispatch by schema field type. `raw` must already be non-empty/trimmed.

    Returns the normalised Python value, or None if the value is invalid for
    its type (caller decides whether that's a rejection or a field warning).
    """
    if field_type == "string":
        return raw
    if field_type == "phone":
        return normalize_phone(raw)
    if field_type == "date":
        d = normalize_date(raw)
        return d.isoformat() if d else None
    if field_type == "decimal":
        d = normalize_decimal(raw)
        return str(d) if d is not None else None
    if field_type == "enum":
        return normalize_enum(raw, values or [])
    raise FieldInvalid(f"unknown field type: {field_type}")
