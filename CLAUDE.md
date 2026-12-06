# Job Scout

A personal agent that finds tech jobs and newly funded startups, classifies them against Afonso's CV, learns from his yes/no decisions, writes a tailored CV and cover letter for the jobs he picks, and tracks his applications. Single user, runs locally in Docker.

## Read before working

| File | What it holds |
|---|---|
| `docs/on_going.md` | current step, what's next, open decisions. **Read it first, update it after every step** |
| `docs/pipeline.md` | how jobs and leads flow through the system, step by step |
| `docs/database.md` | every table, column and relationship |
| `docs/view.md` | database views: implemented and proposed |
| `db/schema.sql` | **the source of truth for the database** |

## Stack

- Python 3.12, managed with **uv** (`pyproject.toml`, `uv.lock`)
- Postgres 16 in Docker (`docker-compose.yml`), with the `pg_trgm` extension
- **psycopg 3** with plain, parameterised SQL. No ORM: the schema is designed by hand and queries should read like it
- **pydantic** to validate every LLM output before it touches the database
- **Ruff** for lint and format, **pytest** for tests

Chosen so far (see `docs/on_going.md`): free NVIDIA embeddings and Google Gemma through OpenRouter, for dedupe only. The other steps' models are chosen by how sensitive their data is. Still open: the exact models, and the review page framework.

## Layout

```
db/schema.sql            database schema, loaded by Docker on first start
docs/                    design docs, on_going.md, regist.md
sources.yaml             starting list of sources, synced into the sources table
src/job_scout/
  db/                    connection and query helpers
  sources/               one parser module per source (name matches sources.name)
  pipeline/              extract, dedupe, enrich, skills, classify, prepare, learn
  llm/                   LLM client wrapper and pydantic output models
  prompts/               prompt templates, named by version (job-v1.md ...)
tests/                   pytest; mirrors src/ layout
```

Create folders as they're needed, not up front.

## How we work

Afonso supervises and wants to **understand and own** every line. So:

1. **Small steps.** One small, reviewable piece at a time (a function, a parser, a migration), never a whole feature in one go.
2. **Say the plan first** in 2-3 lines: what you'll build, which files, why.
3. **Build it with the `write-code` skill.**
4. **Explain after:** what each file does, why it's built that way, and how to try it.
5. **Stop and wait for review.** Don't start the next step on your own.
6. **Commit only with the `commit` skill,** and only after Afonso approves.
7. **Update `docs/on_going.md`,** and when we move on from a finished step, move it to `docs/regist.md` (Afonso's record of what's done; write to it, but **don't read it**, it's not context) and remove it from `on_going.md`.

When something is ambiguous or a design decision isn't in the docs, ask. Don't guess and don't silently change the design.

## Hard rules

- **Never read, print, cat, grep or copy `.env`** or any secrets file. Code loads secrets from environment variables at runtime; you never need their values. If a value is missing, say which variable is needed.
- **`db/schema.sql` is the source of truth.** Never invent tables or columns. A schema change updates `schema.sql` **and** `docs/database.md` in the same step, and says so.
- **Always parameterised SQL.** Never build queries with f-strings or string concatenation.
- **Every LLM output is validated** with a pydantic model before use. Invalid output is rejected and logged, never saved half-parsed.
- **No real LLM or network calls in tests.** Use fixtures and fakes.
- **Respect sources:** no LinkedIn scraping (alert emails only), link back to Arbeitnow, keep Remotive to a few fetches a day, and stay inside each source's terms.
- **The iCloud mail connection only opens the `Job Alerts` folder.**
- **Never delete data** in pipeline code. Rejected and duplicate jobs are kept. The two exceptions: postings not written mostly in English are dropped before they are saved (see the language gate in `docs/pipeline.md`), and the maintenance routine that deletes `job_fetches` rows older than 30 days (see `docs/database.md`).

## Commands

```bash
uv sync                          # install dependencies
uv run ruff check --fix .        # lint
uv run ruff format .             # format
uv run pytest                    # tests
docker compose up -d             # start Postgres
docker compose down -v           # wipe the DB volume (schema reloads on next up)
```

## Code style, in short

Type hints on every function, Ruff clean, a docstring for every module and public function, and comments only for *why*. Full rules are in the `write-code` skill.

## Commits, in short

Conventional Commits, small and atomic, on a feature branch, merged through a pull request, with no attribution trailers. Full rules are in the `commit` skill.
