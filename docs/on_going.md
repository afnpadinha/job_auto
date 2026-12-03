# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Worker, piece 1 (branch `3`, not yet committed). `pipeline/worker.py`: `run_cycle(database_url, client, fetchers, max_workers)` does one pass: `close_abandoned_runs`, then `due_sources`, then each due source's fetch step in a bounded `ThreadPoolExecutor` (4), each on its own connection (the shared `httpx.Client` is thread safe). `FETCHERS` maps a source name to its fetch step (only `arbeitnow` for now); a due source with no entry is skipped with a warning. A step that raises does not stop the others: the exception is logged, returned in the `CycleReport` (`abandoned`, `results`, `skipped`) and the fetch step has already closed its run. Tests in `tests/pipeline/test_worker.py` (7, fake fetch steps, real Postgres): parallel on separate connections (a barrier only passes if all run at once), `max_workers` respected, failure isolation, abandoned run freed then fetched, two cycles racing for one source give exactly one run. Six deliberate bugs were each caught. Not on Docker yet. Not run by anything yet: piece 2 adds the 15-minute timer
- Note: a closed abandoned run still counts as the source's last run, so the source is fetched again after its normal interval, like after any failed run
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: a startup is usually at an early stage (pre-seed to Series A) and a scaleup at a later one (Series B or later), but the border is fuzzy. The database only refuses the clear contradictions (a startup at `series_c_plus`, a scaleup at `pre_seed` or `seed`). The prompt that fills in companies should carry the "usually" guidance
- Decided: the fetch step commits twice: (1) claim the source with `start_run` and commit, so others see it; (2) save the postings and close the run with `finish_run` in one transaction. A failed run is closed and committed in its own step, so its log row is never lost

## Next

1. A link back to Arbeitnow wherever its jobs are shown (their terms): when the review page exists
2. Worker piece 2: the 15-minute timer that calls `run_cycle` (sync `sources.yaml` at start, stop cleanly on a signal)
3. Stage 1 order after that: dedupe, then every parser type (Himalayas, LinkedIn email, EU-Startups RSS, brutkasten, manual paste, careers pages/ATS)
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
