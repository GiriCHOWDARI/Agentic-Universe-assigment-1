from au_ledger.timeutil import ist_date, ist_iso, parse_occurred_at


def test_parse_utc_z():
    dt = parse_occurred_at("2026-10-05T13:20:21Z")
    assert dt.isoformat() == "2026-10-05T13:20:21+00:00"


def test_parse_offset():
    dt = parse_occurred_at("2026-10-01T10:40:19+05:30")
    assert dt.isoformat() == "2026-10-01T05:10:19+00:00"


def test_parse_naive_is_ist():
    # 2026-10-14 23:30:00 IST == 2026-10-14 18:00:00 UTC
    dt = parse_occurred_at("2026-10-14 23:30:00")
    assert dt.isoformat() == "2026-10-14T18:00:00+00:00"


def test_ist_date_rolls_over_midnight():
    # 19:00 UTC == 00:30 IST the next day
    dt = parse_occurred_at("2026-10-14T19:00:00Z")
    assert ist_date(dt) == "2026-10-15"


def test_ist_iso_format():
    dt = parse_occurred_at("2026-10-14T12:25:24Z")  # 17:55:24 IST
    assert ist_iso(dt) == "2026-10-14T17:55:24+05:30"
