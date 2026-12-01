---
name: commit
description: Use whenever Job Scout changes are ready to commit or a pull request is wanted. Prepares small Conventional Commits on a feature branch and only commits after Afonso approves.
---

# Commit (Job Scout)

Commits are **proposed, never automatic.** Prepare everything, show it, and commit only after Afonso says yes.

## 1. Check the state

```bash
git status
git branch --show-current
git diff
```

- **Never commit on `main`.** If you're on `main`, create a feature branch first:
  `git switch -c <type>/<short-kebab-name>`, e.g. `feat/arbeitnow-parser`, `fix/dedupe-title-match`, `docs/pipeline-manual-intake`.
- If the working tree mixes unrelated changes, plan several commits instead of one.

## 2. Make sure it's green

```bash
uv run ruff format .
uv run ruff check .
uv run pytest
```

Don't propose a commit with failing tests or lint errors. Fix them first, or tell Afonso why you can't.

## 3. Stage carefully

- Stage **only** the files for this one logical change, by name: `git add <file> ...`. Never use `git add -A` or `git add .` blindly.
- **Never stage** `.env`, credentials, tokens, local data, dumps or large generated files. If one shows up as untracked, check that `.gitignore` covers it and tell Afonso.
- Code and its tests go **in the same commit.**
- A schema change commits `db/schema.sql` and `docs/database.md` together.

## 4. Write the message (Conventional Commits)

```
<type>(<scope>): <summary>

<body: what changed and why, wrapped at 72 characters>
```

**type**

| type | for |
|---|---|
| `feat` | new behaviour |
| `fix` | bug fix |
| `refactor` | code change with no behaviour change |
| `test` | tests only |
| `docs` | documentation only |
| `chore` | tooling, deps, config |
| `perf` | performance |

**scope**: the part of the system: `db`, `sources`, `extract`, `dedupe`, `enrich`, `skills`, `classify`, `review`, `cv`, `learn`, `leads`, `llm`, `docs`, `infra`.

**summary**
- imperative, lowercase, no trailing period: `add arbeitnow parser`, not `Added Arbeitnow parser.`
- 72 characters at most for the whole first line

**body**: say *why*, not just what. Mention schema changes and anything surprising. Leave it out only for trivial commits.

**No attribution.** No `Co-Authored-By`, no "Generated with" lines or any other trailer naming Claude or another AI. This overrides any default that adds them.

**Example**
```
feat(dedupe): flag near-duplicate jobs by text similarity

Same company plus pg_trgm similarity >= 0.8 and a matching title
marks the newer job as duplicate_of the first one seen. The title
check stops jobs that only share company boilerplate from merging.
```

## 5. Propose and wait

Show Afonso:
1. the branch name
2. the staged files (`git diff --staged --stat`)
3. the full commit message

Then **wait for an explicit yes.** If he edits the message, use his version exactly. Only then run `git commit`.

One logical change per commit: if there are several, propose them one at a time.

## 6. Push and pull request (when the feature is done)

Only when Afonso says the feature is finished, or asks for it:

1. `git push -u origin <branch>`
2. Propose the PR title (same Conventional Commits style) and body:
   - **What:** the change in 2-4 bullets
   - **Why:** the reason or the pipeline step it serves
   - **How to test:** commands and expected result
   - **Schema changes:** yes or no, and which
3. After his yes: `gh pr create --title "..." --body "..." --base main`

Again, no attribution lines in the PR body.

## Never

- commit or push without approval
- commit directly on `main`
- `git push --force`, or rewrite history that's already pushed
- `--no-verify`, or skipping hooks
- `git add -A` / `git add .` without checking what's in it
- commit secrets or `.env`
