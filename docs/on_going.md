# On going

The current step, what's next and what's still open. Updated after every step. When we move on from a step, it moves to `docs/regist.md`.

## Current step

- Arbeitnow fetch, piece 2: the HTTP call (branch `1`, not yet committed). `sources/errors.py` has `FetchError` (an `error_type` plus a readable reason) and `RunErrorType`, moved there from `trigger.py`. `sources/http.py` has `get_json()`: one GET with a User-Agent, a 20-second timeout and redirects followed. Every failure becomes a typed `FetchError`: timeout, network, blocked (403 or 429), http_error (other 4xx or 5xx, with the status), bad_response (not JSON), other. `arbeitnow.fetch_page(client, page=1)` fetches one page (300 postings, newest first) and checks it has a `data` list. Tests use httpx's fake transport, no real network. One live call worked: 300 parsed, 0 failed, 154 kept and 146 dropped by the language gate
- Decided: fetch only the first page per run for now (the API says it updates hourly and asks not to abuse it), add paging later if jobs are missed

## Next

1. Piece 3 of the Arbeitnow fetch step: the step that joins `start_run`, fetch, parse, the language gate, save to `jobs`, `finish_run`. Rules for it:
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
