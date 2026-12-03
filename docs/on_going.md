# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- `jobs.source_urls` (branch `3`, not yet committed). Schema: `source_urls jsonb NOT NULL DEFAULT '{}'`, the link to the job on each source that found it, keyed by `sources.name` (`{"arbeitnow": "https://..."}`), with a CHECK that it is an object of text values only (`strict` JSON path, because the default mode looks inside lists and let `{"a": ["x"]}` through). `jobs.url` now means the job's canonical link: the company's own page whenever we can find it, else the board's page. Updated `schema.sql`, `database.md`, `pipeline.md`. 13 new rule tests in `tests/db/test_rules.py`; four deliberate schema bugs caught. Docker: run `docker compose down -v && docker compose up -d` to reload the schema. Nothing fills `source_urls` yet
- Dedupe piece 2: the ladder (branch `3`, not yet committed). `pipeline/dedupe.py` now compares a new job with the originals of the same company: a known, different location (`same_location`: one starts with the other word for word, a missing one never contradicts) → no; same hash → duplicate whatever the date; otherwise `pg_trgm` similarity ≥ 0.8 **and** `same_title` (case, punctuation and "(m/f/d)" ignored, strict) **and** posted within 14 days (`posted_at`, else `fetched_at`) → duplicate. Most similar wins, then lowest id. Pure logic (`is_duplicate`, `find_original`) is tested without a database in `test_dedupe_rules.py` (37); the SQL side in `test_dedupe.py`. Ten deliberate bugs were each caught, and the tests found a real flaw in the first location rule ("York" matched "New York"). **Not run against real `pg_trgm`**: my sandbox has none, so I used a stand-in `similarity()` that matches pg_trgm on the values I checked; please run the suite on Docker. Nothing calls it from the worker yet
- Decided: one entry per job is the goal. `url` is the company's own page whenever we can reach it, so the unique index alone prevents a second row. When we cannot (only on the board, or the site is out of reach), `url` is the board's page and dedupe by text is the fallback. `source_urls` remembers every board link already seen, so we do not re-resolve known postings each fetch
- Note: a closed abandoned run still counts as the source's last run, so the source is fetched again after its normal interval, like after any failed run
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: a startup is usually at an early stage (pre-seed to Series A) and a scaleup at a later one (Series B or later), but the border is fuzzy. The database only refuses the clear contradictions (a startup at `series_c_plus`, a scaleup at `pre_seed` or `seed`). The prompt that fills in companies should carry the "usually" guidance
- Decided: the fetch step commits twice: (1) claim the source with `start_run` and commit, so others see it; (2) save the postings and close the run with `finish_run` in one transaction. A failed run is closed and committed in its own step, so its log row is never lost

## Next

1. A link back to Arbeitnow wherever its jobs are shown (their terms): when the review page exists
2. `save_posting` fills `source_urls` (`{source name: url}`), and a posting already in any job's `source_urls` counts as seen (needs an index on it)
3. Find the company's own page for a posting and make it `url` (with the careers/ATS parser). Merging a posting into a job that already has that company `url`
4. Dedupe: the last rungs for what the cheap checks leave undecided: an embedding model (needs `pgvector`) and/or an LLM asking "same job?". Measure first how many pairs are undecided on a real page
5. Call `dedupe_new_jobs` from the worker cycle, after the fetches
6. Worker piece 2: the 15-minute timer that calls `run_cycle` (sync `sources.yaml` at start, stop cleanly on a signal)
7. Stage 1 order after dedupe: every parser type (Himalayas, LinkedIn email, EU-Startups RSS, brutkasten, manual paste, careers pages/ATS)
8. A view such as `source_errors` to count errors per source and type per month
9. When we reach the email source: most alert emails only have a link, so `JobPosting.description` must become optional (job marked partial) and a step must fetch the text from the company page

## Open decisions

- **Models:** all through **OpenRouter** (one key, `FREE_KEY` in `.env`), free variants, **for dedupe only**, with fallbacks if a call fails (an undecided pair then stays an original). Embeddings: `nvidia/nemotron-3.5-embed-8b:free` (4096 dimensions by default, 32,768 tokens; NVIDIA's docs say the vector can be cut to its first 1024 or 512 values and re-normalised). Same-job check: `google/gemma-4-26b-a4b-it:free`. The models for the other steps (skills, classification, CV and cover letter) are chosen by **how sensitive the data is**: job text is public, but the CV is personal, so check each provider's terms before that step. To check: free models share one account-wide rate limit (third-party sources say 20 per minute and 50 per day, 1000 per day after a $10 top-up; unconfirmed), so batch several texts per embedding request; and what the providers behind the free models do with the prompts. Vector size to choose for `pgvector` (4096 does not fit its normal index limit of 2000, so likely 1024 or 512): needs the Docker image and the schema change. All calls go through `src/job_scout/llm/`
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), dedupe time window (14 days), easy-gap weight (0.5), English share minimum (0.5)
