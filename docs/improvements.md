# Improvements and why

A running record of things that were changed or made better after the first version, and the reason for each. Newest first. `regist.md` says *what* was built; this file says *what got better and why*, including mistakes that were found and fixed.

## Design changes

| Change | Why |
|---|---|
| **`sync_sources` takes one Postgres advisory lock for the whole sync** (replaces locking rows in id order) | The upserts lock rows in the yaml's order and the switch-off locked the rest in id order, so two syncs with different file contents deadlocked: 12 of 24 syncs in a measured test, 0 of 24 with the lock. Raised by Afonso ("locking in id order is likely to fuck this up"); my claim that it could not deadlock was wrong. |
| **A source dropped from `sources.yaml` is switched off, and the file wins over `active` set by hand** | One place to look: the file. Switching off keeps the runs and jobs. Careers-page sources (created by the app, not in the file) are never touched, and an empty file is refused because it would switch everything off. Replaces the old rule "`active` is only read on insert". |
| **`sources.yaml` is re-read and synced at the start of every worker cycle** (not watched for changes) | The worker runs constantly in Docker, so an edit must not need a restart. Afonso asked if the runner could be told what changed instead. Re-reading costs milliseconds, nothing would use a change sooner than the next cycle, a file watcher can miss edits made on a Mac and mounted into Docker, and skipping unchanged files would stop the file from correcting the database. A bad file is logged and the cycle runs with the database as it is. |
| **The runner's stop is an event, not a sleep**: SIGTERM and Ctrl+C set it, the cycle that is running finishes, the wait between cycles ends at once | `docker stop` must not need a kill, and no run may be left open. A `time.sleep(900)` could not be interrupted. A test caught that my first test of this never set the event during the wait. |
| **Dedupe runs at the end of every worker cycle, also when nothing was fetched** | If a dedupe crashed, the next cycle catches those jobs up. A dedupe error is returned in the report and never undoes the fetch. |
| **Finding a company's careers page is not gated by the LLM**: posting link, then the company site, then probing the ATS feeds, the LLM only as a fallback | Afonso's call. Code is cheaper, testable and does not depend on a free quota. Same cheap-to-expensive shape as dedupe. |
| **Dedupe compares only jobs of the same company**, cheapest check first: location, then exact hash, then similarity + title + date within 14 days | Time and location were Afonso's ideas. A same-day, same-text posting in another city is a different opening, not a duplicate, and an exact repost a month later is almost always the same role. |
| **The original is the job deduped first, not the one with the lowest id**, behind a lock per company | A long fetch can hold a low id that other workers cannot see yet, so ids do not say who came first. The lock stops two copies handled at once from both becoming originals. |
| **`jobs.source_urls` (jsonb, source name to link) and `url` = the company's own page when we have it** | Afonso's goal: one entry per job, not one per board. The unique `url` then prevents duplicates by itself; text dedupe is the fallback; `source_urls` remembers every board link seen. |
| **Embeddings will be stored as plain arrays, not `pgvector`** | We only compare jobs of the same company, a few dozen at most, so Python can do it. No Docker image change, and the full 4096 numbers fit. (I first said `pgvector` was needed; that was wrong.) |
| **No `llm_calls` table** | Afonso asked whether we need the logs. We do not: a 429 from OpenRouter stops the calls, and a log line is enough for one user. |
| **Shared HTTP layer (`job_scout/http.py`), with separate `HttpError`, `FetchError` and `LlmError`** | Afonso pointed out the errors were source-shaped. A used-up free quota or a missing key has no meaning for `source_runs.error_type`, so each caller maps the plain `HttpError` to its own kind. |
| **Free OpenRouter models for dedupe only, with fallbacks; other steps pick a model by how sensitive their data is** | Everything free for the one step that only sees public job text; the personal CV stays out of free tiers until its terms are checked. |

## Mistakes found and fixed

| What | How it was found | Fix |
|---|---|---|
| Said the two-sweeps test proves the company lock | I removed the lock and checked which test fails: only the twin-jobs test | Renamed the worker test, wrote in a comment what it proves and which test proves the lock |
| `same_location` treated "New York" and "York" as the same place | A unit test on a case I invented | Word-for-word prefix match instead of containment |
| `source_urls` CHECK let `{"a": ["x"]}` through | A rule test | `strict` JSON path, because the default mode looks inside lists |
| Stand-in `similarity()` for my sandbox disagreed with `pg_trgm` (0.2857 against 0.3636) | Compared against a known `pg_trgm` value | Fixed the padding; the stand-in is only for my local runs, your Docker uses the real extension |
| A schema hole: a company stage without a type slipped through the CHECK (`NULL IN (...)` is unknown, not false) | Database rule tests | `coalesce(..., false)` and a second CHECK |
| A test asserted that a 204 with no body is a valid JSON answer | It failed | Test what was meant: a 2xx other than 200 is not an error |
| An Arbeitnow posting with an impossible `created_at` raised outside the per-item handling, so one bad item lost the whole page of 300 and closed the run as `other` | Codex report, finding 2 | A bad date becomes `posted_at = None`: the posting is still good, only the date is unusable |
| A posting that failed extraction once reserved its URL for ever: the corrected version was silently skipped and the job stayed failed | Codex report, finding 3 | `save_posting` repairs the failed row in place, atomically (`ON CONFLICT DO UPDATE ... WHERE status = 'extraction_failed'`), keeping the id and merging the source links |
| A source's address in `sources.yaml` was silently ignored: the Arbeitnow parser had its own copy of the URL, so editing the yaml changed the database row and nothing else | Codex report, finding 7 | The worker hands the fetcher the source's `base_url` and the hard-coded address is gone. Afonso chose this over keeping the URL in code, because per-company careers pages will need their address from the database anyway |
| Commits were made without showing the message first | Afonso noticed | Show only the message and wait for a yes |
| `sync_sources_file` only caught the errors I listed, so a `sources.yaml` with invalid UTF-8 would have ended the worker loop | Codex probed our code and wrote `docs/codex_report.md` (finding 1); I reproduced it with a failing test first | It now catches any error, logs it and returns False: a loop that must not die should not depend on a list of known failures. Three tests (bad bytes, an unplanned error, the cycle still running) |
| A runner test claimed to prove the wait ends at once, but set `stop` during the cycle, before the wait began | Mutation check: a wait that ignored `stop` still passed | New test using an event that announces when the loop starts waiting, then sets `stop` |

## Habits that came out of these

- **Mutation checks:** break the code on purpose and confirm a test fails. They showed that a "race" test did not need the lock (the two-sweeps test), and that a guard in `dedupe_job` was dead code, which was then removed.
- **Measure before claiming:** the deadlock numbers, the postings-per-company count and the `pg_trgm` values were measured, not guessed.
- **Say what a test proves**, and which other test proves the rest.
