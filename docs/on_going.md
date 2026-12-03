# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Close abandoned runs (branch `2`, not yet committed). `close_abandoned_runs(conn, max_age=MAX_RUN_AGE)` in `pipeline/trigger.py`: closes every run still open after `max_age` (12 minutes, one constant `MAX_RUN_AGE`, under the 15 minute worker cycle) with `finished_at` now, `error` "abandoned: run was still open after 12 minutes" and `error_type` `other` (no schema change), and returns how many it closed. A closed run counts as a failure in `source_health`, and its source can be started again. Tests: 6 in `test_trigger.py` and 1 in `test_trigger_concurrency.py` (two workers closing the same stale runs close each exactly once). Passed on a scratch Postgres 16, not yet on Docker; checked that two deliberate bugs in the SQL make tests fail. Not called from anywhere yet: the worker loop will call it before picking due sources. Decided: the error type stays `other`, no dedicated `abandoned` type
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: the fetch step commits in pieces, not once at the end: (1) claim the source with `start_run` and commit, (2) save the postings in one transaction, (3) close the run with `finish_run` and commit, also when the fetch failed, so the log row is never lost

## Next

1. Piece 3b of the Arbeitnow fetch step: the step that joins `start_run`, `fetch_page`, `parse_arbeitnow`, the language gate, the save functions and `finish_run`. Rules for it:
   - `source_runs.failed` = postings in that run that could not be read. `source_runs.error` = the whole run failed, with its `error_type`.
   - always log **why**: `error` gets the specific reason, never just "failed". A posting that can't be read gets its reason in `jobs.last_error`
   - postings dropped by the language gate count in `found`, not in `new`
   - a link back to Arbeitnow wherever its jobs are shown (their terms)
2. The 15-minute worker loop, once there is a parser to run
3. Skip sources that have no parser module (warning), once the first parser exists
4. A view such as `source_errors` to count errors per source and type per month
5. When we reach the email source: most alert emails only have a link, so `JobPosting.description` must become optional (job marked partial) and a step must fetch the text from the company page

## Open decisions

- **LLM provider and model** for extraction, skills, classification and CV writing
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), easy-gap weight (0.5), English share minimum (0.5)
