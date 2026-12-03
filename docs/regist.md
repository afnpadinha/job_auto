# Register

Finished steps, newest first. A step moves here from `on_going.md` once we move on from it. Each entry names the branch and the commit, so `git show <commit>` shows the exact change.

| Step | Branch | Commit | What was built |
|---|---|---|---|
| Error types on runs | `0` | `74c8606` | Enum `run_error_type` (http_error, blocked, timeout, network, bad_response, other) and `source_runs.error_type`, required together with `error`. `finish_run()` takes `error_type`. Updated `schema.sql` and `database.md`. Verified on Docker (28 tests pass). |
| Pipeline step 0, Trigger | `0` | `dea0ad9` | `src/job_scout/pipeline/trigger.py`: `due_sources()` reads `source_health WHERE is_due`, `start_run()` opens a `source_runs` row, `finish_run()` records counts or an error. None commit. 6 tests in `tests/pipeline/test_trigger.py`. Verified on Docker (26 tests pass). Added `docs/regist.md`. |
| `source_health` view | `0` | `a7751b7` | View with last run, last success, consecutive failures and `is_due` (ignores inactive and `paste` sources). 7 tests in `tests/db/test_source_health.py`. Updated `view.md` and `database.md`. |
| `sources.yaml` and sync | `setup` | `5294361` | `sources.yaml` (arbeitnow, himalayas, linkedin, eu_startups, manual). `src/job_scout/sources/sync.py`: `load_sources()` validates the YAML, `sync_sources()` upserts by name, never deletes, never re-activates a source switched off in the DB. Added `pyyaml`. Verified on Docker. |
| DB connection helper | `setup` | `7fff35e` | `src/job_scout/db/connection.py`: `database_url()` reads `DATABASE_URL`, `connect()` opens a psycopg connection. Verified on Docker. |
| Postgres host port | `setup` | `7ad25f0` | Uncommon host port in `docker-compose.yml`, because the usual ones are often taken. Tests run with `uv run --env-file .env pytest`. |
| Test Postgres fixture | `setup` | `edfe128` | `tests/conftest.py`: loads `db/schema.sql` into the database in `TEST_DATABASE_URL`, rolls back after each test, refuses any database not ending in `_test`. Verified on Docker. |
| Project skeleton | `setup` | `6165ced` | `pyproject.toml` (uv, Ruff with docstring checks, pytest), `uv.lock`, `src/job_scout/` package, one smoke test. |
| Design docs, schema, setup | `pipeline` | `6491a18` | `docs/pipeline.md`, `database.md`, `view.md`. `db/schema.sql` (23 tables, 2 views, tested on Postgres 16). `docker-compose.yml` and `.env.example`. `CLAUDE.md`, `write-code` and `commit` skills. |
