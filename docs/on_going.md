# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Arbeitnow fetch, piece 3a: saving to the database (branch `1`, not yet committed). `src/job_scout/pipeline/save.py`: `find_or_create_company()` (names matched ignoring case), `save_posting()` (a new `jobs` row with `raw`, status `new`, linked to the run) and `save_failure()` (an `extraction_failed` row with the reason in `last_error`, `extraction_attempts` 1 and the original data in `raw`). Duplicates are stopped by the database itself (`ON CONFLICT` on the unique company name and unique job URL), not by a check first. Each returns whether it inserted. None commit. 8 tests in `tests/pipeline/test_save.py`; passed on a scratch Postgres 16, not yet on Docker. `description_hash` is left empty for the dedupe step
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed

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
