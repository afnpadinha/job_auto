# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Arbeitnow fetch step, piece 3b (branch `2`, not yet committed). `pipeline/fetch.py`: `fetch_arbeitnow(conn, client, source_id)` claims the source with `start_run` and commits, fetches one page, parses it, keeps English postings, then saves the postings and closes the run with `finish_run` in one transaction (counts always match what was saved). Returns a `FetchOutcome` (run_id, found, new, failed, dropped, error), or None if the source is already being fetched (no request is made). `found` counts everything the API returned including the dropped non-English postings; `new` the inserted jobs; `failed` the unreadable postings plus any posting the database cannot store (a NUL character): each posting has its own savepoint, so such a posting loses only itself and is logged. A `FetchError` closes the run with its type and reason; anything unexpected rolls back the saves, closes the run as `other` with the exception text, and is re-raised. Tests in `tests/pipeline/test_fetch.py` (15, fake HTTP, real Postgres, they commit and clean up after themselves), including a second worker skipping a source while the first is mid-fetch (coordinated with events, no sleeps). Passed on a scratch Postgres 16, not yet on Docker; four deliberate bugs in the step were each caught. Not called from anywhere yet: the worker loop will call it
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: a startup is usually at an early stage (pre-seed to Series A) and a scaleup at a later one (Series B or later), but the border is fuzzy. The database only refuses the clear contradictions (a startup at `series_c_plus`, a scaleup at `pre_seed` or `seed`). The prompt that fills in companies should carry the "usually" guidance
- Decided: the fetch step commits twice: (1) claim the source with `start_run` and commit, so others see it; (2) save the postings and close the run with `finish_run` in one transaction. A failed run is closed and committed in its own step, so its log row is never lost

## Next

1. A link back to Arbeitnow wherever its jobs are shown (their terms): when the review page exists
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
