# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Error types on runs (branch `0`, not yet committed): new enum `run_error_type` (http_error, blocked, timeout, network, bad_response, other) and column `source_runs.error_type`, required together with `error`. `finish_run()` takes `error_type`. Schema change: `db/schema.sql` and `docs/database.md` updated together. 15 DB tests pass on a scratch Postgres 16, not yet on Docker. A later view (e.g. `source_errors`) can count errors per source and type per month

## Next

1. First source parser: Arbeitnow (API), plus the fetch step that calls the Trigger functions. Rules for it:
   - `source_runs.failed` = postings in that run that could not be read. `source_runs.error` = the whole run failed.
   - always log **why**: `error` gets the specific reason (status code, timeout, exception message), never just "failed". A posting that can't be read gets its reason in `jobs.last_error`
2. The 15-minute worker loop, once there is a parser to run
3. Skip sources that have no parser module (warning), once the first parser exists

## Open decisions

- **LLM provider and model** for extraction, skills, classification and CV writing
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), easy-gap weight (0.5)
