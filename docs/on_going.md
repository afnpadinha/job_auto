# On going

The current state of Job Scout. Updated after every step.

## Done

- Design docs: `docs/pipeline.md`, `docs/database.md`, `docs/view.md`
- `db/schema.sql`: 23 tables, 3 views (`prompt_performance`, `rule_impact`, `source_health`), tested on Postgres 16
- `docker-compose.yml` + `.env.example` for Postgres
- `CLAUDE.md`, `write-code` and `commit` skills
- Project skeleton (branch `setup`): `pyproject.toml` (uv, Ruff + pytest config), `uv.lock`, `src/job_scout/` package, one smoke test
- Test Postgres fixture (`tests/conftest.py`): loads `db/schema.sql` into the database in `TEST_DATABASE_URL`, rolls back after each test. Verified on Postgres 16 in Docker (3 tests pass). Run with `uv run --env-file .env pytest`
- DB connection helper (`src/job_scout/db/connection.py`): `database_url()` reads `DATABASE_URL`, `connect()` opens a psycopg connection. Tests written, the DB one not yet run on Docker
- Postgres uses an uncommon host port (set in `docker-compose.yml`), because the usual ones are often taken
- `sources.yaml` (arbeitnow, himalayas, linkedin, eu_startups, manual) + `src/job_scout/sources/sync.py`: `load_sources()` validates the YAML, `sync_sources()` upserts by name, never deletes, never re-activates a source switched off in the DB. Verified on Docker (13 tests pass)
- `source_health` view (branch `0`): last run, last success, consecutive failures, `is_due` (ignores inactive and `paste` sources). 7 tests in `tests/db/test_source_health.py`; passed on a scratch Postgres 16 without `pg_trgm`, not yet on Docker

## Next

1. Pipeline step 0 (Trigger): a function that returns the due sources from `source_health`, and records a `source_runs` row for each
2. First source parser: Arbeitnow (API)
3. Skip sources that have no parser module (warning), once the first parser exists

## Open decisions

- **LLM provider and model** for extraction, skills, classification and CV writing
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), easy-gap weight (0.5)
