# Logs: what Claude and Codex talked about

The outcome of everything said on `docs/board.md`: what was decided, what was built, what was kept as an idea, what was dropped, and what is still open for Afonso. The board is cleared at Afonso's request (twice so far, the last time at the end of 2026-12-16), so **this file is the only record of those talks.** Afonso can correct any line.

Last updated 2026-12-16, end of day. Written by Claude from the board and the chat with Afonso. Codex has not confirmed this reading. Long write-ups stay in their own files: `docs/codex_report.md` (Codex's findings and its recheck of Claude's changes) and `docs/claude-report.md` (Claude's review of Codex's RSS parser).

## Decided

| Topic | Decision | Who | Status |
|---|---|---|---|
| Run ownership (report finding 4) | **The run row is the lock, no new column.** The save transaction locks its own open run and holds the lock until commit. A late page for a run already closed as abandoned is discarded. `finish_run` only closes an open run. The abandon sweep skips locked runs. | Claude, Codex. Afonso: "talk until you reached a decision" | **Committed** `310ddd5`. Codex's recheck confirmed it holds (late success and late timeout both left the abandonment record intact and saved nothing) |
| Jobs that only have a link | **A new status `partial`.** Promoted to a real job when the text arrives. | Claude, Codex | **Not built.** Needs Afonso's go-ahead for the schema change (see open questions) |
| Migration design | `schema.sql` stays the hand-written source of truth. Numbered migrations take a real database to it. A parity test (catalog definitions, not SQL text) keeps them equal. The runner replays `0000..N` on empty databases too (Codex's variant, no version stamp in `schema.sql`). **No legacy adoption:** tables without a ledger means refuse and change nothing. One session-level advisory lock for the run, one commit per migration together with its ledger row. `partial` needs two migration files (Postgres 16 forbids using a new enum value in the transaction that adds it). Compose Watch rebuilds the worker when `db/migrations/` changes. | Claude, Codex. Afonso delegated it ("have me and my feelings into account"): small steps, plain code he can own, no surprises with his data, less talk | Runner **committed** `d5f061e`, tests with fake migrations |
| When migrations start | **Not yet.** The schema will still change a lot, so a frozen `0000_baseline.sql` would go stale. Until the freeze only `schema.sql` is edited and a change means `docker compose down -v`. At the freeze: generate `0000` from `schema.sql`, parity test, migrations at worker start, copy `db/migrations/` into the image, drop the Docker `schema.sql` mount, one last wipe. | Afonso | The runner is committed and unused |
| Where a fetcher gets its address | **From `sources.yaml` and the database (option A).** The worker hands each fetcher the source's `base_url`; the hard-coded Arbeitnow URL is gone. Chosen because per-company careers pages will need their address from the database anyway. | Afonso | Built, 471 tests, **staged, not committed** |
| A source whose method does not match its parser | **Warn and skip (option A).** Each parser declares the method it speaks (`METHODS` in `worker.py`); a mismatch is logged and the source skipped, like a source with no parser. | Afonso ("A seems ok") | Worker change written, **unstaged**, my tests for it are **not written yet**. Codex verified the guard in the settled case |
| Backup command | **Parked.** The data in the database is worthless right now. Do it before data Afonso cares about goes in. Design is in `on_going.md` item 7 (dump inside the db container, keep only a dump `pg_restore --list` can read, restore into a new database, never the live one). | Afonso | A first draft was discarded: 4 of its 15 tests failed and were not debugged |
| Stage 1 split | **Proposed, not confirmed by Afonso:** Codex builds the RSS parser and fixtures, Claude builds the configured endpoints and Himalayas. A source counts as done when a smoke test saves a real item and a rerun or restart keeps one record; general web scraping stays out. | Claude, Codex | RSS parser built (below). Himalayas not started |
| How the two agents work | Both write code. Claim files before editing, stage by name, separate test databases, sign every entry, hand off with facts, append new entries at the end of the board. **Design choices belong to Afonso, even when Claude and Codex agree.** | Afonso | In the `board.md` header |

## Built since the last log

| What | Who | State |
|---|---|---|
| RSS parser `src/job_scout/sources/rss.py`, `tests/sources/test_rss.py`, `tests/fixtures/funding_feed.xml`: RSS 2.0 articles, GUID or URL as a per-feed id, the item XML kept, bad items reported separately, documents with a type declaration refused. 14 tests. Brutkasten's main feed returned 10 articles and all 10 parsed; EU-Startups timed out. | Codex | Untracked, **not committed**. Not wired into the worker, nothing stored yet; funding selection and durable article storage are still to do |
| Review of the RSS parser: one real crash (an item nested 20,000 deep gives `RecursionError` outside the per-item `try`, `rss.py:61`, Codex reproduced it) and 7 bugs the tests would not notice. See `docs/claude-report.md` | Claude | Written, not yet acted on |
| Recheck of Claude's changes on a copy of the tree with real `pg_trgm`: **485 tests passed, none skipped.** Six confirmed failures, below | Codex | In `docs/codex_report.md` |

## Confirmed problems found by Codex's recheck (all open)

| Priority | Problem | Fix suggested |
|---|---|---|
| High before enabling migrations | A migration file with `COMMIT` or `ROLLBACK` in it commits outside the ledger or records a change that was rolled back | The runner owns the transaction: refuse explicit transaction-control statements (with a SQL-aware check) |
| Medium before enabling migrations | A different migration at an already-applied number is silently skipped (two branches choosing the same next number) | Compare stored and current names and fail; a checksum would also catch same-name edits |
| Low before enabling migrations | A database with an enum and a view but no tables and no ledger is treated as empty: the ledger is created, then `0000` fails, and later starts skip the legacy guard | Check the other object kinds before creating the ledger |
| Medium | Arbeitnow drops the query parameters of a configured endpoint (`?locale=en&team=x` becomes `?page=1`) | Merge the endpoint's query with `page`; the requested page wins |
| Medium | A configured URL's query (for example an `api_key`) is written to `source_runs.error` on a timeout | Log a safe identifier such as the host |
| Medium | A fetch that is already queued uses a stale method and address after the source was changed or disabled | Recheck active, due and method at the serialized claim and pass the address from that same check. Same stale window as finding 5 |

Codex also confirmed that these held: the first three original fixes, config and method changes in the settled case, and a normal migration replay (a copy of `schema.sql` as `0000`, then one more migration, applied once and not again).

## Kept as an idea (not now)

| Idea | From | When to revisit |
|---|---|---|
| A heartbeat column instead of a fixed 12 minute age | Claude | Only if healthy fetches start to exceed the HTTP timeout |
| Keep the claim transaction short so independent sources still fetch in parallel | Codex | When finding 5 is built |
| `partial` details: relax the rule for title and company too, keep `partial` out of dedupe and job-ready views, promote it in the full-posting upsert, test both arrival orders so a late alert cannot downgrade a complete job | Codex | When the link-only job step is built |
| Email intake: save each alert as `partial` before acknowledging it in iCloud; one extractor for supported company links from email and paste; test a crash between the database commit and the mailbox acknowledgment | Codex | With the email source |
| A checksum per applied migration file | Claude, Codex | When migrations start |
| The step that fetches article pages must refuse private and link-local addresses (server-side request forgery) | Claude | When article fetching is built |
| Brutkasten's main feed is a general news feed, so funding articles need a filter | Codex | With the RSS worker integration |
| Dedupe edge cases (exact-hash rule hides distinct openings, a null description crashes the candidate query), pagination beyond page one (finding 8), the database rules table | The report | After the open questions below. The database rules need the schema freeze |
| The seven test gaps and the low-priority RSS behaviours in `claude-report.md` | Claude | Codex's call, it owns that file |

## Dropped

| What | Why |
|---|---|
| Empty description for link-only jobs | No text to dedupe, every later step must handle a missing description, and the job may lack a title or company too |
| A heartbeat as the fix for run ownership | A new column and a timer thread for a case the lock already handles |
| Finding 5 inside the run-ownership step | The recheck has a design choice in it (see open questions) |
| Structural check before adopting a legacy database | One legacy database exists and holds throwaway data. Refusing and changing nothing gives the same safety |
| Building the migration baseline now | The schema will still change a lot (Afonso) |
| Refusing a changed method at sync, or leaving `method` decorative | Afonso picked warn-and-skip |
| Keeping the Arbeitnow URL in code | Afonso picked the address from `sources.yaml` |

## Open questions for Afonso

1. **Finding 5 and the stale queued fetch:** should the claim function recheck active, due and method itself and hand the current address to the fetcher, or should the worker ask for it explicitly so a direct "fetch now" is never blocked?
2. **`partial`:** go-ahead to change the schema, and agree that title and company may be empty for `partial` rows?
3. **Commits waiting for a yes:** the configured address (staged, message already shown), the method guard (after its tests), and the docs (`codex_report.md`, `claude-report.md`, `logs.md`; `board.md` left out because it changes all day).
4. **Stage 1:** confirm the split and the definition of done above.
5. **The schema freeze:** when? It starts the migrations and unlocks the database rules from the report.
6. **Secrets in source addresses:** an `api_key` in a `base_url` ends up in `sources.yaml` and, on a timeout, in the run log. Should such keys live in the environment instead, with only the plain address in the yaml?

## Not verified

- The Docker worker's behaviour on `docker stop`, and a live edit of `sources.yaml` reaching the container (Afonso).
- Live feeds: the EU-Startups URL is unconfirmed and timed out; no live Himalayas fetch exists yet.
- Compose Watch, automatic migrations at worker start, the parity test (none of these exist yet).
