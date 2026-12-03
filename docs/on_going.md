# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Dedupe in the worker (branch `4`, not yet committed). `run_cycle` calls `dedupe_new_jobs` on its own connection after all fetches finish, every cycle, also when nothing was fetched (so jobs an earlier failed dedupe left are caught up). `CycleReport` gains `duplicates` and `dedupe_error`; a failing dedupe is logged and returned, never raised, and the fetched jobs stay saved. No new race: dedupe locks one company at a time and re-deduping a job gives the same answer. Tests in `test_worker.py` (5 new): dedupes what the fetches saved, catches up with nothing fetched, runs after every fetch, a failure is reported and the next cycle recovers, two cycles at once end consistent. Five deliberate bugs were caught. Note: the two-cycles test does **not** prove the lock (two sweeps visit jobs in the same order); `test_two_copies_deduped_at_the_same_time_give_exactly_one_original` does, and fails without it
- **Dedupe ladder, last rungs: parked.** We went back to the main route (wire dedupe into the worker, the timer, the parsers) and will build these after it, once there is real data to measure how many pairs the cheap rungs leave undecided. Pieces, one at a time: (1) one real call to OpenRouter to confirm the answer format (uses 1 of the 50 daily calls; the user runs it, with `FREE_KEY` from `.env`); (2) a column on `jobs` for the embedding (plain array of numbers, no `pgvector`); (3) the embedding rung: embed new jobs in one batch, compare by meaning within the same company; (4) a Gemma chat client that answers "same job?" as JSON validated with pydantic, several pairs per call; (5) the Gemma rung, with fallbacks (a failed call leaves the pair as an original), a counter in memory, a 429 stops the calls, and one lock around the whole sweep so two sweeps do not spend the quota twice. Still to measure afterwards, on a real page: how many pairs reach each rung
- Decided: one entry per job is the goal. `url` is the company's own page whenever we can reach it, so the unique index alone prevents a second row. When we cannot (only on the board, or the site is out of reach), `url` is the board's page and dedupe by text is the fallback. `source_urls` remembers every board link already seen, so we do not re-resolve known postings each fetch
- Note: a closed abandoned run still counts as the source's last run, so the source is fetched again after its normal interval, like after any failed run
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: a startup is usually at an early stage (pre-seed to Series A) and a scaleup at a later one (Series B or later), but the border is fuzzy. The database only refuses the clear contradictions (a startup at `series_c_plus`, a scaleup at `pre_seed` or `seed`). The prompt that fills in companies should carry the "usually" guidance
- Decided: the fetch step commits twice: (1) claim the source with `start_run` and commit, so others see it; (2) save the postings and close the run with `finish_run` in one transaction. A failed run is closed and committed in its own step, so its log row is never lost

## Next

1. A link back to Arbeitnow wherever its jobs are shown (their terms): when the review page exists
2. A posting already listed in any job's `source_urls` counts as seen (needs an index on it, and must be race-safe: one open run per source already stops two workers saving the same source's postings, but check again when this is built). Needed once the company's own page becomes `url`
3. Find the company's own page for a posting and make it `url` (with the careers/ATS parser). Merging a posting into a job that already has that company `url`
4. Worker piece 2: the 15-minute timer that calls `run_cycle` (sync `sources.yaml` at start, stop cleanly on a signal)
5. Stage 1 order after dedupe: every parser type (Himalayas, LinkedIn email, EU-Startups RSS, brutkasten, manual paste, careers pages/ATS)
6. A view such as `source_errors` to count errors per source and type per month
7. When we reach the email source: most alert emails only have a link, so `JobPosting.description` must become optional (job marked partial) and a step must fetch the text from the company page

## Open decisions

- **Models:** all through **OpenRouter** (one key, `FREE_KEY` in `.env`), free variants, **for dedupe only**, with fallbacks if a call fails (an undecided pair then stays an original). Embeddings: `nvidia/nemotron-3.5-embed-8b:free` (4096 dimensions by default, 32,768 tokens; NVIDIA's docs say the vector can be cut to its first 1024 or 512 values and re-normalised). Same-job check: `google/gemma-4-26b-a4b-it:free`. The models for the other steps (skills, classification, CV and cover letter) are chosen by **how sensitive the data is**: job text is public, but the CV is personal, so check each provider's terms before that step. To check: free models share one account-wide rate limit (third-party sources say 20 per minute and 50 per day, 1000 per day after a $10 top-up; unconfirmed), so batch several texts per embedding request; and what the providers behind the free models do with the prompts. All calls go through `src/job_scout/llm/`
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), dedupe time window (14 days), easy-gap weight (0.5), English share minimum (0.5)
