# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- One run per source at a time (branch `1`, not yet committed). Schema: unique index `source_runs_one_open_uq` on `source_runs (source_id) WHERE finished_at IS NULL`, so a source has at most one unfinished run (`schema.sql`, `database.md`, `pipeline.md` updated). `start_run()` now returns `int | None`: None means the source is already running and the caller must skip it. It still does not commit; the caller commits right after, so others see the claim. Tests: 3 more in `test_trigger.py` and `test_trigger_concurrency.py` (two threads with their own connections and a barrier, 10 rounds, exactly one winner each; checked that it fails with 2 winners when the index is removed). Passed on a scratch Postgres 16, not yet on Docker. **Known gap:** a crash leaves an unfinished run that blocks its source, so the next step is closing runs left open too long
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: the fetch step commits in pieces, not once at the end: (1) claim the source with `start_run` and commit, (2) save the postings in one transaction, (3) close the run with `finish_run` and commit, also when the fetch failed, so the log row is never lost

## Next

1. Close abandoned runs: a function that closes a run left open for more than an hour (a crash) as failed, error "abandoned", before a new one starts. Needs an `error_type`: probably `other`
2. Piece 3b of the Arbeitnow fetch step: the step that joins `start_run`, `fetch_page`, `parse_arbeitnow`, the language gate, the save functions and `finish_run`. Rules for it:
   - `source_runs.failed` = postings in that run that could not be read. `source_runs.error` = the whole run failed, with its `error_type`.
   - always log **why**: `error` gets the specific reason, never just "failed". A posting that can't be read gets its reason in `jobs.last_error`
   - postings dropped by the language gate count in `found`, not in `new`
   - a link back to Arbeitnow wherever its jobs are shown (their terms)
3. The 15-minute worker loop, once there is a parser to run
4. Skip sources that have no parser module (warning), once the first parser exists
5. A view such as `source_errors` to count errors per source and type per month
6. When we reach the email source: most alert emails only have a link, so `JobPosting.description` must become optional (job marked partial) and a step must fetch the text from the company page

## Open decisions

- **LLM provider and model** for extraction, skills, classification and CV writing
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), easy-gap weight (0.5), English share minimum (0.5)
