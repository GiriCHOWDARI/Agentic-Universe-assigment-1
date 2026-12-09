# Submission

## Candidate
- **Name:** Giri Chowdari Vemana
- **Assignment chosen:** A (Data)
- **Time spent (honest estimate):** ~7h

## How to run
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python assignment-a-data/tools/generate_data.py --seed 42 --scale small --out data

cd solution
python -m au_ledger ingest ../data/drop_1
python -m au_ledger ingest ../data/drop_2
python -m au_ledger report --out ../reports

python -m pytest
```

## Design

**Storage: SQLite**, one file at `solution/.state/ledger.db`, created on first
run. Four tables carry the real state:

- `leads` — one row per `(workflow_id, phone_hash)` identity. PII columns:
  `phone_enc` / `name_enc` (Fernet-encrypted, reversible) and `phone_hash`
  (HMAC-SHA256, one-way — this is what we match events against, so the
  pipeline never needs to decrypt a phone to do its job). `phone_last4` is
  kept in the clear on its own — four digits alone aren't identifying and
  the schema doesn't mark it `pii`. Everything that isn't PII and isn't the
  reference field lives in a `fields_json` blob, so the same table serves
  both workflows' different optional-field sets without a schema migration
  per workflow.
- `ledger` — the append-only interaction ledger. Every well-formed,
  non-duplicate event ever ingested lives here forever, including ones
  currently unlinked (`lead_id IS NULL`). An override is a new row, never an
  edit to the original `disposition.set` row.
- `rejections`, `stats` — back `rejections.csv` and the cumulative counters
  in `data_quality.json`.
- `ingested_lead_files` / `ingested_event_files` — every file path we've
  ever successfully processed. This is what makes `ingest` idempotent *and*
  incremental: re-running it on a drop just skips every file in these
  tables, in O(files) time, not O(rows).

**Linking.** Rather than try to resolve an event's lead at the moment it's
inserted, every event goes into the ledger with `lead_id = NULL`, and a
single `linking.backfill()` pass runs after all new files in an `ingest`
call are loaded:
1. Resolve everything with a `phone_hash` against `leads` directly.
2. Resolve `disposition.override` rows (no phone, only `call_id`) by
   borrowing the `lead_id` of any sibling ledger row with the same
   `call_id` that pass 1 just resolved.

Both are plain `UPDATE ... WHERE lead_id IS NULL AND EXISTS (...)` statements
over the *whole* table, so a lead that shows up in drop 2 retroactively
resolves events that were orphaned after drop 1 — "events can arrive before
their lead" and "orphan counts reflect final state" both fall out of this
for free, with no special-cased "pending" queue to maintain.

**Report generation** is plain Python over two in-memory structures built
from the DB (`LeadFacts`, one per lead; `Call`, one per `call_id` that has a
`call.initiated` row), not SQL aggregation — see Decisions below for why.

## Decisions & assumptions

| Decision | Why | Alternative considered |
|---|---|---|
| SQLite, not Postgres | Zero external services needed to run the pipeline from a clean clone or in CI; `docker-compose.yml` is genuinely optional per the README | Postgres — would need real transactions under concurrent ingest, which this single-process CLI doesn't have |
| Resolve links in a global backfill pass, not inline at insert time | Makes "event arrives before its lead" and "orphan counts reflect final state" correct automatically, with one code path instead of two (inline-resolve + separate backfill-for-stragglers) | Resolve inline where possible and only backfill the leftovers — more code, same result, more ways to get the ordering subtly wrong |
| Per-file skip table instead of a content hash or drop-level marker | Matches the two things the spec actually asks for: re-running `ingest` on a seen drop is a no-op, and `drop_1` + `drop_2` ⟺ everything-at-once. File path is unique within a drop already (the generator never reuses a batch filename), so hashing contents would have added cost with no new guarantee | Hash file contents — more robust to a file being edited in place after ingestion, which never happens here |
| `fields_json` for non-identity, non-reference fields | The two workflows have different optional-field sets (`policy_expiry`/`premium_amount` vs. `product`/`order_date`); one JSON blob avoids either a wide sparse table or a per-workflow table | A generic EAV table — more "normalized" but much worse to query and no real benefit here since nothing downstream queries individual optional fields |
| An unrecognised disposition code is still *stored* in the ledger (with `unknown_disposition_events` bumped), just excluded when computing effective disposition at report time | Keeps the ledger genuinely append-only and complete — "ignore it" reads as "don't let it affect derived facts," not "don't write it down" | Drop the row entirely — simpler, but throws away information the append-only principle says to keep |
| A timestamp that fails to parse is treated as a malformed line | The spec only names "not valid JSON, or no `event_id`" as malformed, but doesn't say what to do with an unparseable `occurred_at` either — and every report field depends on having a valid time | Keep the row with a null timestamp — would need every downstream query to defend against it for a case that (per the generator) doesn't occur |
| `report` recomputes everything from the DB every time rather than caching | Five small CSV/JSON files from ≤150k leads; recomputation takes single-digit seconds even at `--scale large` (see Results) — caching would be solving a problem that doesn't exist yet | An incremental materialized view, updated on each `ingest` — real win only shows up at a scale this isn't being graded at |

## Failure modes considered

- **Re-running `ingest` on an already-seen file**: no-op, by the file-skip
  table — covered by `test_pipeline_integration.py` and a manual run (see
  Results).
- **A lead that never shows up**: its events stay `lead_id IS NULL` forever
  and are counted once in `orphan_events`; they never enter any of the five
  reports.
- **An event for a `call_id` whose other events never arrive** (a lone
  `disposition.override`): stays unlinked, same as above, until (if ever)
  a sibling event resolves.
- **A row that's a duplicate across two different ingested files in the
  same run**: handled identically to a duplicate across two separate
  `ingest` invocations — detection is a DB-level `UNIQUE(event_id)`
  constraint, not a per-call in-memory set, so ordering of files within one
  call doesn't matter.
- **Crash mid-`ingest`**: each file's `INSERT`s and its `ingested_*_files`
  marker row aren't wrapped in one transaction per file (SQLite autocommits
  by default here, and we `conn.commit()` once at the very end of the whole
  `ingest` call). A crash mid-run can therefore leave some *already-flushed*
  rows inserted without their file's marker committed, which means a
  restart would reprocess that one file — safe, because duplicate
  event_ids are rejected by the unique constraint and a re-processed lead
  row just re-merges onto the same identity (idempotent either way), just
  not free of wasted work. **Not handled**: true atomicity per file (would
  need an explicit `BEGIN`/`COMMIT` per file, which I ran out of time to
  wire through cleanly alongside the single cumulative-stats table).
- **What's not handled at all**: concurrent `ingest` processes against the
  same DB file (SQLite's file locking means the loser just blocks or
  errors, it doesn't corrupt anything, but there's no retry logic); a
  workflow directory under `leads/` with no matching schema file (logged to
  stderr and skipped, not silently ignored, but also not treated as a hard
  error — the batch_003 alias-header case is **not** a case of this: it's
  the same schema, just different column names, so ordinary header
  matching handles it with no special case at all).

## Testing

51 tests, `python -m pytest` from `solution/`:
- **Normalisation** (`test_normalize.py`): every phone format from the
  generator (plain, `+91`-spaced, leading-zero, dashed, parenthesised) plus
  five invalid shapes; all four date formats plus three impossible/garbage
  dates; four currency-prefix forms plus negative/garbage; enum
  case-folding; header normalisation.
- **Timestamps** (`test_timeutil.py`): all three `occurred_at` forms parse
  to the same instant when they should, including the explicit
  naive-means-IST rule and an IST-date rollover across a UTC midnight.
- **Derived facts** (`test_report_logic.py`): override-beats-set,
  latest-of-several-sets, all four bucket branches (including the
  all-telephony-failed one, which is easy to get backwards),
  `ever_success` vs. `current_disposition` (the first is "any call, ever,"
  the second is "most recent call that has one" — a lead whose most recent
  call has *no* disposition should skip to an earlier one).
- **Integration** (`test_pipeline_integration.py`): a hand-built two-drop
  scenario covering rejection + correct row numbering with a blank row in
  the middle, duplicate-row merge (last-write-wins), an event that's an
  orphan after drop 1 and resolves once its lead arrives in drop 2,
  duplicate event_id dedup, a malformed line, and a direct byte-level check
  that the raw SQLite file contains neither the plaintext name nor the
  plaintext phone number used in the fixture.

**Not tested**: the CLI's argument parsing itself (only the functions it
calls); concurrent access; Postgres (never implemented, see Decisions).

## Results

Ran against `--scale large` (seed 42: ~140k leads, ~633k event lines) on a
single core, end to end from a clean DB:

| Step | Time |
|---|---|
| `ingest data_large/drop_1` | 18.5s |
| `ingest data_large/drop_2` | 21.6s |
| `report --out reports_large` | 5.9s |
| **Total** | **~46s** |

Well under the 2-minute stretch target. The two `ingest` calls dominate;
`report` is cheap because it's a handful of `SELECT`s plus in-memory
grouping over ≤150k leads.

Nothing in the data surprised me beyond what the README already flags as
intentional dirt — the one thing worth calling out is that a decent fraction
of "orphan" events in the single-drop runs are the generator's deliberate
"pure orphans: calls to numbers that were never uploaded" (see
`generate_data.py`), which never resolve — that's expected, not a pipeline
bug, and the counter in `data_quality.json` is cumulative across both drops'
final state, not per-drop.

## If I had another day

1. Wrap each file's processing in its own transaction (`BEGIN`/`COMMIT` per
   file, including its `ingested_*_files` marker row) so a crash mid-run
   can't leave a file half-applied-but-unmarked.
2. Do the report aggregation in SQL instead of Python (the stretch goal I
   skipped) — mainly to see how much of the 5.9s `report` time is Python
   overhead versus genuine I/O.
3. True incremental processing for `drop_2` (only re-scan files added since
   the last run at the *directory* level, not just the *file* level I
   already have) — not meaningfully different at this scale, but would
   matter for truly large daily drops.
4. A production note I'd otherwise write out in full: for 100k leads/day
   I'd move `ingest` to a scheduled job per drop (not re-scanning the whole
   history each time — the file-skip table already supports that), add a
   dead-letter table for rows that fail unexpectedly (not just the
   spec'd rejection/orphan categories), and make `report` incremental by
   tracking a high-water mark per workflow rather than recomputing from
   scratch every run once the lead count gets much larger than this.
