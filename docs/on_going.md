# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Database rules tests (branch `2`, not yet committed). `tests/db/test_rules.py`: for the 4 tables the code writes to (`companies`, `sources`, `source_runs`, `jobs`) every rule has a test that inserts bad data and expects the exact database error (not null, unique, check, foreign key, unknown enum value), and a test that valid data of the same kind is accepted. 96 tests, e.g. hours 1 to 80 with min not above max, a job that counts needs company, title and description, a job's run must belong to its source, one open run per source, a company with jobs or a source with runs cannot be deleted, defaults. A refused insert runs in a savepoint so one test can try several. Passed on a scratch Postgres 16, not yet on Docker; removed six real rules one at a time and the tests caught each. The tests found that a stage with no type slipped through the `companies` CHECK (`NULL IN (...)` is unknown, and a CHECK accepts unknown). Decided: a stage other than `public` now requires the type startup or scaleup, so the CHECK in `schema.sql` is tightened (`coalesce(..., false)`), a second CHECK refuses the clear stage and type contradictions, and `database.md` is updated; whoever sets a stage sets the type in the same step. The other 19 tables get their rule tests when the code starts writing to them
- Test database created by Docker (branch `2`, not yet committed): `db/init_test_db.sql` (`CREATE DATABASE job_scout_test;`) is mounted in `docker-compose.yml` as `002_test_database.sql`, so it runs on the first start right after the schema, and `docker compose down -v` no longer needs a manual `createdb`. The SQL ran fine on a scratch Postgres; the compose mount itself is not tried here (no Docker), so the first real test is `docker compose down -v && docker compose up -d` on your Mac. The comment about `createdb` in your `.env.example` is now out of date; left untouched because that file is yours
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed
- Decided: a startup is usually at an early stage (pre-seed to Series A) and a scaleup at a later one (Series B or later), but the border is fuzzy. The database only refuses the clear contradictions (a startup at `series_c_plus`, a scaleup at `pre_seed` or `seed`). The prompt that fills in companies should carry the "usually" guidance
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
