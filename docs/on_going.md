# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Arbeitnow parser (branch `1`, not yet committed), piece 1 of the fetch step: `src/job_scout/sources/models.py` (`JobPosting`, the common shape every source produces, plus `ParseFailure` and `ParseResult`) and `src/job_scout/sources/arbeitnow.py` (`parse_arbeitnow()`). Tested against a real sample in `tests/fixtures/arbeitnow_sample.json`, no network. Also read all 300 postings of a real page with 0 failures
- Plain-text descriptions (branch `1`, not yet committed): `src/job_scout/text.py` `html_to_text()` turns HTML into plain text, keeping paragraphs, list items (`- `) and punctuation, dropping scripts and styles, and handling double-escaped HTML and tags cut off at the end. `parse_arbeitnow` stores it in `description`; the original HTML stays in `raw`. `pipeline.md` and `database.md` updated. Tests in `tests/test_text.py`
- Language gate (branch `1`, not yet committed), piece 1b: `src/job_scout/pipeline/language.py`, `keep_english()` keeps only postings with at least half of their text in English (`ENGLISH_SHARE_MINIMUM = 0.5`, one constant) and drops the rest before they are saved. Uses `lingua-language-detector` with six languages, local, no LLM. On a real page of 300 postings it keeps 192 and drops 108 (84 German, 22 French, 2 Dutch). The detector is noisy on short English text (a plain paragraph scored 0.69), so the limit leans towards keeping. `pipeline.md` and the "never delete" rule in `CLAUDE.md` updated. Tests in `tests/pipeline/test_language.py`. Not wired into a fetch step yet
- Decided for Arbeitnow: `remote: true` becomes `remote`, anything else stays empty (Arbeitnow does not say onsite or hybrid). `job_types` maps to `employment_type` only for clear labels, the rest stays empty for the LLM fallback. `description` is plain text
- To do when we reach the email source: most alert emails only have a link, so `JobPosting.description` must become optional (job marked partial) and a step must fetch the text from the company page

## Next

1. Rest of the Arbeitnow fetch step. Rules for it:
   - piece 2: the HTTP call (pages, a clear `error_type` per failure)
   - piece 3: the step that joins `start_run`, fetch, parse, save to `jobs`, `finish_run`
   - `source_runs.failed` = postings in that run that could not be read. `source_runs.error` = the whole run failed.
   - always log **why**: `error` gets the specific reason (status code, timeout, exception message), never just "failed". A posting that can't be read gets its reason in `jobs.last_error`
   - a link back to Arbeitnow wherever its jobs are shown (their terms)
2. The 15-minute worker loop, once there is a parser to run
3. Skip sources that have no parser module (warning), once the first parser exists
4. A view such as `source_errors` to count errors per source and type per month

## Open decisions

- **LLM provider and model** for extraction, skills, classification and CV writing
- **Review page framework:** Streamlit (fastest) or FastAPI + HTML (more control)
- **Which proposed views to implement next** (essential ones left: `review_queue`, `job_skill_match`)
- **Schema:** `company_id` on `sources` for careers page sources
- **brutkasten** RSS feed URL to confirm (not in `sources.yaml` yet)
- **EU-Startups feed URL** in `sources.yaml` comes from the docs and is unconfirmed: the site returned 403 to an automated request, so the RSS parser may need a different approach
- **Thresholds to tune with real data:** match threshold, borderline band, dedupe similarity (~0.8), easy-gap weight (0.5)
