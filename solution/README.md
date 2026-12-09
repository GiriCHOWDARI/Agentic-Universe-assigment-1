# Interaction Ledger & Reporting Pipeline (Assignment A)

See `../SUBMISSION.md` for design, decisions and trade-offs. This file is just
exact commands.

## Setup

From the repo root:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Generate data

```bash
python assignment-a-data/tools/generate_data.py --seed 42 --scale small --out data
```

## Run

All commands below are run from inside `solution/` (so `assignment-a-data/`
resolves relative to the repo root two levels up — see `cli.py:REPO_ROOT`).
State (the SQLite DB and the PII keyfile) lives in `solution/.state/` and is
created on first run; delete that folder to start over.

```bash
cd solution
python -m au_ledger ingest ../data/drop_1
python -m au_ledger ingest ../data/drop_2
python -m au_ledger report --out ../reports
```

Re-running `ingest` on a drop you've already ingested is a no-op (prints
"ingested 0 new ... file(s)"). Running both drops into a fresh DB in either
order (separately, or merged into one directory) produces byte-identical
reports — see `tests/test_pipeline_integration.py` and the manual check
described in `SUBMISSION.md`.

To use Postgres instead of SQLite, point `--db` at a different driver would
require swapping `db.py`'s `sqlite3.connect` for `psycopg2`; this submission
ships with SQLite only (see SUBMISSION.md, Decisions).

## Test

```bash
cd solution
pip install -r ../requirements.txt
python -m pytest
```

## Layout

```
solution/
├── au_ledger/
│   ├── cli.py            # `ingest` / `report` subcommands
│   ├── db.py              # schema + connection helper
│   ├── crypto.py          # PII encryption + phone HMAC
│   ├── normalize.py        # phone/date/decimal/enum/header normalisation
│   ├── timeutil.py          # UTC/IST timestamp handling
│   ├── schema_loader.py      # reads schemas/*.json, dispositions.csv
│   ├── ingest_leads.py        # lead validation, rejection, merge
│   ├── ingest_events.py        # event ingestion into the ledger
│   ├── linking.py               # resolves orphans against leads
│   └── report.py                 # the five report files
└── tests/
```
