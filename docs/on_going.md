# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- `source_urls` filled on save (branch `4`, not yet committed). `save_posting` and `save_failure` now store `{source name: link}` in `jobs.source_urls`, reading the source name in SQL (no extra query per posting), and `{}` when there is no usable link. A posting skipped because its `url` already exists leaves the saved job's `source_urls` alone. Tests in `test_save.py` (7 new) and `test_fetch.py` (1 new); four deliberate bugs were caught. The check "is this posting already in any job's `source_urls`" is not built yet: while `url` is always the board's own link, `ON CONFLICT (url)` is enough, and it is needed only once the company's own page becomes `url`
- Decided: one entry per job is the goal. `url` is the company's own page whenever we can reach it, so the unique index alone prevents a second row. When we cannot (only on the board, or the site is out of reach), `url` is the board's page and dedupe by text is the fallback. `source_urls` remembers every board link already seen, so we do not re-resolve known postings each fetch
- Note: a closed abandoned run still counts as the source's last run, so the source is fetched again after its normal interval, like after any failed run
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: a startup is usually at an early stage (pre-seed to Series A) and a scaleup at a later one (Series B or later), but the border is fuzzy. The database only refuses the clear contradictions (a startup at `series_c_plus`, a scaleup at `pre_seed` or `seed`). The prompt that fills in companies should carry the "usually" guidance
- Decided: the fetch step commits twice: (1) claim the source with `start_run` and commit, so others see it; (2) save the postings and close the run with `finish_run` in one transaction. A failed run is closed and committed in its own step, so its log row is never lost

## Next

1. A link back to Arbeitnow wherever its jobs are shown (their terms): when the review page exists
2. A posting already listed in any job's `source_urls` counts as seen (needs an index on it, and must be race-safe: one open run per source already stops two workers saving the same source's postings, but check again when this is built). Needed once the company's own page becomes `url`
3. Find the company's own page for a posting and make it `url` (with the careers/ATS parser). Merging a posting into a job that already has that company `url`
4. Dedupe, the embedding rung: a column on `jobs` for the vector (a plain array of numbers, **no `pgvector`**: we only compare jobs of the same company, a few dozen at most, so Python can compare them, and the full 4096 numbers fit); embed new jobs in one batch per sweep; compare by meaning. Measure first how many pairs the cheap rungs leave undecided on a real page
5. Dedupe, the Gemma rung: `google/gemma-4-26b-a4b-it:free` asked "same job?" for the pairs still undecided, several pairs per call; a counter in memory, a 429 stops the calls, a failed call leaves the pair as an original. To decide: retry undecided jobs another day (needs a marker on the job)
6. Call `dedupe_new_jobs` from the worker cycle, after the fetches
7. Worker piece 2: the 15-minute timer that calls `run_cycle` (sync `sources.yaml` at start, stop cleanly on a signal)
8. Stage 1 order after dedupe: every parser type (Himalayas, LinkedIn email, EU-Startups RSS, brutkasten, manual paste, careers pages/ATS)
9. A view such as `source_errors` to count errors per source and type per month
10. When we reach the email source: most alert emails only have a link, so `JobPosting.description` must become optional (job marked partial) and a step must fetch the text from the company page

## Open decisions

- **Models:** all through **OpenRouter** (one key, `FREE_KEY` in `.env`), free variants, **for dedupe only**, with fallbacks if a call fails (an undecided pair then stays an original). Embeddings: `nvidia/nemotron-3.5-embed-8b:free` (4096 dimensions by default, 32,768 tokens; NVIDIA's docs say the vector can be cut to its first 1024 or 512 values and re-normalised). Same-job check: `google/gemma-4-26b-a4b-it:free`. The models for the other steps (skills, classification, CV and cover letter) are chosen by **how sensitive the data is**: job text is public, but the CV is personal, so check each provider's terms before that step. To check: free models share one account-wide rate limit (third-party sources say 20 per minute and 50 per day, 1000 per day after a $10 top-up; unconfirmed), so batch several texts per embedding request; and what the providers behind the free models do with the prompts. All calls go through `src/job_scout/llm/`
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), dedupe time window (14 days), easy-gap weight (0.5), English share minimum (0.5)
