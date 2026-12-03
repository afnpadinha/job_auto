---
name: write-code
description: Use for any code change in Job Scout - new modules, parsers, pipeline steps, SQL, tests. Builds one small, tested, explained step and stops for review.
---

# Write code (Job Scout)

Afonso supervises and wants to understand every line. Each run of this skill builds **one small step**, proves it works, explains it and stops.

## 1. Load context

1. Read `docs/on_going.md` to see where things stand.
2. Read the parts of `docs/pipeline.md`, `docs/database.md` and `db/schema.sql` that this step touches. Use the real table and column names; never invent any.
3. Look at the existing code next to where you'll work, and match its patterns.

## 2. Plan, in 2-3 lines

Say which files you'll create or change, what they'll do, and why this step comes now. If the step would be bigger than about 150 lines of new code, split it and propose the first piece. If a design decision is missing from the docs, ask before writing code.

## 3. Write the code

**Python**
- Python 3.12, managed with uv. Add dependencies with `uv add <pkg>` (`uv add --dev` for dev tools), never by hand-editing the lockfile.
- **Type hints on every function,** parameters and return. Use modern syntax: `list[str]`, `X | None`.
- **Small functions that do one thing.** Keep logic pure where possible (input in, output out) and push I/O (DB, HTTP, IMAP, LLM) to the edges, so the logic is testable.
- **Reuse existing code.** Before writing a function or class, look for an existing one that already does the job. Reuse it when its behaviour fits. If two callers share the same logic, extract that logic into one function and preserve the behaviour each caller relies on.
- **Use OOP where it clarifies responsibilities.** Use a class when related operations share state or depend on the same resource, such as a source transformations, such as parsing a date, as functions.
- **Use threads for independent I/O-bound work.** When several independent operations spend most of their time waiting, consider a bounded `ThreadPoolExecutor`. Choose the worker limit according to the source's rate limits and the available resources. Collect every worker's result so failures are handled and recorded.
- **Prevent race conditions by design.** Give each worker its own inputs and return its result to the caller for aggregation. If workers must modify shared state, protect the whole read–modify–write operation with a lock. For database work, give each concurrent transaction its own connection and enforce cross-worker guarantees with database constraints or atomic SQL. Never rely on a separate “check, then insert” to prevent duplicates.
- **Names over comments:** clear names first.
- **Docstrings:** one per module (what it's for) and one per public function (what it does, args, returns, raises). Short, Google style.
- **Comments only for *why*:** a non-obvious decision, a source quirk, a trade-off. Never restate what the code does.
- **Errors:** never swallow exceptions. Catch only what you can handle, log with context, re-raise or record (e.g. `last_error`). No bare `except:`.
- **Logging:** the `logging` module, never `print`, in library code.
- **Config:** read from environment variables. Never read or open `.env`. If a variable is needed, name it and add it to `.env.example` with a placeholder.

**SQL and the database**
- psycopg 3, plain SQL, **always parameterised** (`%s` / `%(name)s`). Never use f-strings for queries.
- Use transactions for steps that must succeed together, e.g. writing a decision and updating `jobs.status`.
- Rely on the schema's constraints; don't re-implement them in Python. Catch the specific error (e.g. a unique violation) when it carries meaning, like a duplicate.
- A schema change updates `db/schema.sql` and `docs/database.md` together.

**LLM calls**
- Go through `src/job_scout/llm/`, never call a provider SDK directly from pipeline code.
- Each call has a pydantic model for its output. Validate before use; on failure, log and reject, never save partial data.
- Prompts live in `src/job_scout/prompts/` as files named by version (`job-v1.md`). Never hard-code prompt text in Python.

**Sources**
- One parser module per source in `src/job_scout/sources/`, named after `sources.name`. Every parser returns the same job structure.
- Stay within each source's terms (see `CLAUDE.md`).

## 4. Test it

- **Concurrency:** When a step introduces threads, test what must remain true if two workers act at the same time. For example, submit the same source job twice and verify that only one row is stored. Use a barrier or event to coordinate workers at the relevant point. Avoid timing-based tests that depend on `sleep()`. Also verify that a worker failure reaches the caller or is recorded as the step requires.
- Write pytest tests **with the code, in the same step,** mirroring the `src/` layout under `tests/`.
- **Logic:** plain unit tests, with edge cases (empty input, missing fields, weird formats).
- **Database:** test against a real test Postgres (a separate `job_scout_test` database with `db/schema.sql` loaded fresh for the test session). Each test runs in a transaction that is rolled back.
- **LLM and network:** never real calls. Use saved fixture responses (e.g. a real Arbeitnow JSON sample, a sample alert email) and fake LLM clients that return fixed JSON, including invalid JSON to test rejection.
- Run and make sure everything passes:
  ```bash
  uv run ruff format .
  uv run ruff check --fix .
  uv run pytest
  ```
  Fix anything that fails before reporting. Never skip or delete a test to make it pass.

## 5. Explain and stop

Report in this shape:
1. **What I built:** one line per file, saying what it does.
2. **Why it's built this way:** the key decisions, briefly.
3. **How to try it:** the exact command, and what you should see.
4. **Tests:** what they cover; ruff and pytest results.
5. **Next step:** one suggestion. Don't start it.

Then update `docs/on_going.md` (done / next / open decisions) and **wait for Afonso's review.** Commit only through the `commit` skill, after he approves.

## Definition of done

- [ ] Small, single-purpose step
- [ ] Type hints everywhere, docstrings on module + public functions, why-comments only
- [ ] Parameterised SQL; schema names match `db/schema.sql`
- [ ] LLM output validated with pydantic
- [ ] Tests written and passing; ruff clean
- [ ] No secrets touched; `.env` never read
- [ ] Explained; `docs/on_going.md` updated
