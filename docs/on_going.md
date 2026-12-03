# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Dedupe, piece 1: exact match (branch `3`, not yet committed). `pipeline/dedupe.py`: `description_hash(text)` (lowercase, punctuation and spacing ignored, sha256), `dedupe_job(conn, job_id)` stores the hash and sets `duplicate_of` to the original of the same company with the same hash (None if it is the original), `dedupe_new_jobs(conn)` sweeps every `new` job without a hash, committing after each. The original is the job deduped first, not the lowest id. `dedupe_job` takes a Postgres advisory lock per company (`pg_advisory_xact_lock`), so two copies deduped at once cannot both become originals. Tests: `test_dedupe.py` (hash and DB rules, 9) and `test_dedupe_concurrency.py` (two workers on twins, two sweeps at once, the sweep skipping failures; they commit and clean up). Five deliberate bugs were caught; two others changed nothing, so the code was simplified. Not on Docker yet. Not called from the worker yet
- Note: a closed abandoned run still counts as the source's last run, so the source is fetched again after its normal interval, like after any failed run
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: a startup is usually at an early stage (pre-seed to Series A) and a scaleup at a later one (Series B or later), but the border is fuzzy. The database only refuses the clear contradictions (a startup at `series_c_plus`, a scaleup at `pre_seed` or `seed`). The prompt that fills in companies should carry the "usually" guidance
- Decided: the fetch step commits twice: (1) claim the source with `start_run` and commit, so others see it; (2) save the postings and close the run with `finish_run` in one transaction. A failed run is closed and committed in its own step, so its log row is never lost

## Next

1. A link back to Arbeitnow wherever its jobs are shown (their terms): when the review page exists
2. Dedupe piece 2: text similarity (`pg_trgm`, ~0.8) **and** a matching title. Needs a decision on what "matching title" means
3. Call `dedupe_new_jobs` from the worker cycle, after the fetches
4. Worker piece 2: the 15-minute timer that calls `run_cycle` (sync `sources.yaml` at start, stop cleanly on a signal)
5. Stage 1 order after dedupe: every parser type (Himalayas, LinkedIn email, EU-Startups RSS, brutkasten, manual paste, careers pages/ATS)
6. A view such as `source_errors` to count errors per source and type per month
7. When we reach the email source: most alert emails only have a link, so `JobPosting.description` must become optional (job marked partial) and a step must fetch the text from the company page

## Open decisions

- **LLM provider and model** for extraction, skills, classification and CV writing
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), easy-gap weight (0.5), English share minimum (0.5)
