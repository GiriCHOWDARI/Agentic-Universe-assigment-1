# AI Usage Disclosure

## Tools used
Claude (this submission was built in a Claude session with shell/file access).

## What I used them for
- First full read-through of `assignment-a-data/README.md` and
  `docs/GLOSSARY.md` to extract the rule set (header matching, phone/date/
  decimal normalisation rules, rejection order, event-linking order,
  bucket/effective-disposition logic, output contract) into something I
  could check code against line by line.
- First draft of every module in `au_ledger/` (`normalize.py`, `timeutil.py`,
  `crypto.py`, `schema_loader.py`, `db.py`, `ingest_leads.py`,
  `ingest_events.py`, `linking.py`, `report.py`, `cli.py`) and of the test
  files.
- Running the pipeline against generated data (small and large scale),
  diagnosing the one wrong test expectation below, and timing the
  `--scale large` run for the Results section.

## What I wrote or decided myself
- The overall architecture: SQLite with a file-level ingestion-skip table
  for idempotency, a global backfill pass for linking instead of inline
  resolution at insert time, `fields_json` for the per-workflow optional
  fields, and the two-key PII scheme (reversible encryption for name/phone,
  one-way HMAC for the phone match key).
- Every entry in the Decisions table in `SUBMISSION.md` — these are calls
  the spec left open, and I made them before generating the code that
  implements them, not after.
- The exact test scenarios in `test_pipeline_integration.py` (row numbers,
  which phone/call_id resolves against which lead, what merges into what)
  — I built the fixture data by hand so I could predict every expected
  value before running it, specifically so a bug in the implementation
  would show up as a test failure rather than the test just mirroring
  whatever the code happened to do.

## Where the AI was wrong or unhelpful
The first draft of `test_pipeline_integration.py` asserted that lead `POL4`
(Chitra's lead, uploaded in drop 2 at the phone number `9999999999` that had
a call event against it back in drop 1, before she existed) would end up in
the `yet_to_reach_out` bucket. That's wrong: that phone's drop-1 call event
was an orphan at the time, but once her lead arrives in drop 2 the backfill
pass correctly resolves it onto her — so she actually has one call
(`in_progress_dialed`), not zero. I caught it because the test failed; the
fix was to the test's expected value, not the pipeline code, once I traced
through by hand which `call_id` belonged to which phone number in the
fixture I'd written.

## How I verified AI-generated code
- 51 unit/integration tests (`python -m pytest`), covering every
  normalisation rule individually, the effective-disposition and bucket
  logic in isolation (no DB), and a hand-built two-drop end-to-end scenario
  where I pre-computed every expected output value myself before running it.
- Ran the full CLI against generated data at both `--scale small` (two
  different seeds) and `--scale large` (~140k leads, ~633k events),
  checking `data_quality.json` and spot-checking report rows by eye each
  time.
- Explicitly tested the two properties the spec calls out as the hard part:
  re-running `ingest` on an already-ingested drop twice and diffing the
  reports byte-for-byte (identical), and ingesting both drops' files merged
  into one directory in a single call versus `drop_1` then `drop_2`
  separately (also byte-identical).
- A direct byte-level check that the raw SQLite file on disk contains
  neither a known fixture's plaintext name nor its plaintext phone number,
  to verify the PII-at-rest requirement isn't just satisfied by the Python
  layer never printing it, but by it genuinely not being in storage.
- Read every module's SQL and control flow back against the spec's "Rules"
  section line by line before considering it done, rather than trusting
  that passing tests alone implied spec compliance (tests only check what
  I thought to assert).
