# Job Scout: pipeline

How a job or lead moves from the internet to an application. Table and view names refer to `database.md` and `view.md`.

**Who does what**
- **Code:** deterministic steps (fetching, matching, checks, saving)
- **LLM:** reading messy text and judging fit. Its output is always JSON, checked by code before saving
- **You:** decisions only. You never type data in, but nothing important happens without your yes

## Overview

```mermaid
flowchart TD
  T[0. Trigger: worker every 15 min] --> F[1. Fetch]
  F --> E[2. Extract]
  E -->|fails| X[(job_fetches: failed, retried)]
  E --> D[3. Dedupe, as the job is saved]
  D -->|same job| S[(stop: attached to the job we have)]
  D --> C[4. Enrich company]
  C --> K[5. Extract skills]
  K --> CL[6. Classify]
  CL --> R[7. Review: you]
  R -->|no + reason| L[Learning loop]
  R -->|yes| P[8. Prepare CV + cover letter]
  P --> A[9. Apply and track: you]

  M[Paste a job: you] --> ME[Fetch link or read text]
  ME --> D
  N[Funding news RSS] --> LE[Extract companies + reason]
  LE --> LC[Enrich + classify lead]
  LC --> LR[Review lead: you]
  LR -->|yes| O[Outreach + watch careers page]
  O -->|job appears| F
  LR -->|no + reason| L

  L --> PR[New prompt draft]
  PR --> RT[Regression test]
  RT -->|passes| CL
```

---

## Sources: where jobs come from

There are four ways in. `method` is the column in `sources`.

| Method | How it works | Starting sources |
|---|---|---|
| `api` | GET a URL, receive jobs as JSON | Arbeitnow (EU, no key; link back to them), Himalayas (remote, no key) |
| `email` | read job alert emails from the iCloud `Job Alerts` folder over IMAP | LinkedIn, Wellfound, karriere.at alerts |
| `ats` | GET a company's applicant tracking system feed | Greenhouse, Lever, Ashby, Personio, per company |
| `rss` | read a news feed | EU-Startups Funding (`eu-startups.com/category/fundin/feed/`), brutkasten (feed URL to confirm) |
| `paste` | you paste a link or the job text | the `manual` source |

Remotive also has a free API, but its public feed is small and delayed by 24 hours, so it's low priority.

**LinkedIn:** there's no public API, and scraping breaks its terms and risks your account. Job alert emails are the safe route.

**How sources get into the database**
1. **Starting list:** `sources.yaml` in the repo, synced into `sources` at the start of every worker cycle (matched by `name`), so an edit needs no restart. The file is the boss of the sources it lists: new entries are inserted, existing ones updated (including `active`), and a source dropped from the file is **switched off**, never deleted. Careers-page sources are created by the app and never touched by the sync. An empty or broken file is refused and logged, and the worker carries on with what is in the database. Each entry needs a parser module with the same name, otherwise it's skipped with a warning.
2. **Careers pages:** created automatically when a company you care about (a lead, or a job you said yes to) has a careers page on a known ATS.
3. **Discovery (later):** the learner proposes new sources, and you approve them like rules.

**iCloud setup (once)**
1. Create an app-specific password at account.apple.com (Sign-In and Security → App-Specific Passwords). It needs two-factor authentication on your Apple ID.
2. Add an iCloud Mail rule that moves job alert emails into a `Job Alerts` folder.
3. Put your iCloud address and the app password in `.env`.

The agent connects to `imap.mail.me.com:993` and only ever opens that one folder.

---

## Jobs flow

### 0. Trigger
| | |
|---|---|
| Who | code |
| When | every 15 minutes (`pipeline/runner.py`, started with `python -m job_scout`). A cycle that is still running is never cut short: the next one starts 15 minutes after it ends |
| Before | sync `sources.yaml` into `sources` (see Sources, below). A bad file is logged and the cycle runs with what the database has |
| First | close runs left open for more than 12 minutes (a crashed worker) as failed, "abandoned", so their source is not blocked forever. A run whose row is locked is skipped: its worker is saving, so it is alive |
| Then | fetch the due sources side by side (at most 4 at a time, one thread and one database connection each). A due source with no parser is skipped with a warning. A source that fails does not stop the others: its error is logged and kept in its run |
| Stopping | SIGTERM (`docker stop`) or Ctrl+C: the running cycle finishes, the wait between cycles ends at once, no run is left open. A crashed cycle (database down, a bug) is logged and the loop tries again next time |
| Reads | `source_health WHERE is_due` |
| Writes | one `source_runs` row per due source, committed straight away before fetching |
| Run ownership | the save transaction locks its own run row first and holds the lock until it commits. If the run was closed as abandoned while the worker was slow, the late page is discarded and the abandonment record is left as it is: closing a run only works while it is open |
| One at a time | the open run row is the lock: the database allows one unfinished run per source, so if two workers pick the same source, one gets the run and the other skips it |

### 1. Fetch
| | |
|---|---|
| Who | code |
| api | GET the newest page from the source's `base_url` (the address in `sources.yaml`, handed to the fetcher by the worker, so editing it changes where the fetch goes): one request, a 20-second timeout, a User-Agent, redirects followed. Arbeitnow: only the first page (300 postings) per run, more pages only if jobs turn out to be missed |
| email | open `Job Alerts`, read new emails, move them to `Processed` |
| ats | GET the company's job feed |
| Language gate | right after parsing: only **English** postings are kept. A posting with less than half of its title + description in English (German, French, Dutch...) is dropped before it is saved, and never enters the pipeline. It still counts in `found`, not in `new`. Detected by a local detector (no LLM) that splits the text by language. It leans towards keeping: a text whose language can't be detected is kept. This is the one case where a posting is not kept; the classifier's "requires German" filter rule is separate |
| Order | claim the source (the open run row, committed), fetch, parse, language gate, then save the postings and close the run in one transaction. A posting the database cannot store (such as a NUL character) is counted in `failed` and logged, the others are saved. Anything unexpected rolls back that run's saves and closes it as `other` |
| Staging | each posting is also staged next to its job, in the same savepoint: `job_fetches` gets one row per link (the raw payload, `done` when it was read, `failed` with the reason and one more attempt each time the same link fails again, never downgraded once `done`), and a posting that became a job, or turned out to be a job we already have, gets a `job_listings` row for its source. Seeing the same link again updates those rows (`fetched_at`, the run, `last_seen`) instead of adding more. A posting or failure without a link cannot be matched, so each one adds a `job_fetches` row until the 30 day cleanup removes it |
| Writes | `source_runs` counts: found, new, failed, error; `job_fetches` and `job_listings` as above |
| On failure | the run records the reason in `error` and its category in `error_type` (timeout, network, blocked, http_error, bad_response, other). Three failed runs in a row show a warning on the review page (`source_health`) |

### 2. Extract
| | |
|---|---|
| Who | code first, LLM as fallback |
| api / ats | fields map straight onto the job. The description is converted from HTML to **plain text** (line breaks, list items and punctuation kept); the original HTML stays in `raw` |
| email | title, company, location and link come from the email. The full description is fetched from the company's ATS or careers page. If none is found, the email snippet is used and the job is marked partial |
| Messy text | hours, work mode and contract type are read by the LLM |
| Writes | `jobs` (company, `canonical_url`, title, location, work mode, contract type, description and its `description_hash`, `posted_at`), unless the posting is a job we already have (step 3), and the staging rows described in step 1. The raw payload lives in `job_fetches`, not in `jobs` |
| On failure | **no job is created.** The posting is staged in `job_fetches` as `failed`, with the reason in `last_error` and `extraction_attempts` + 1 each time the same link fails again; it is retried when a later run fetches it again. When the same link later arrives readable, it becomes a normal new job and its `job_fetches` row turns `done` (the failed tries stay counted). A job that already exists is never overwritten. The database decides the winner if two workers save the same link at once |

The minimum to count as a job is company, title and description (a `needs_text` job may lack the description). The database rejects anything less. There is no "failed" job status: a posting that cannot be read is only a `failed` row in `job_fetches`.

### 3. Dedupe
| | |
|---|---|
| Who | code, inside `save_posting`: there is no separate step or sweep |
| When | as each posting is saved, so a duplicate never becomes a row and nothing is left to dedupe later |
| Rule | **exact matches only, for now.** A posting is a job we already have when its link is already a job's `canonical_url`, or when a job of the **same company** has the same `description_hash` (case, punctuation and spacing ignored) at the same place (compared without case or edge spaces; a missing place counts as empty) |
| How | the database decides, not a check followed by an insert: `save_posting` inserts with `ON CONFLICT DO NOTHING` against the unique link and the unique index `jobs_same_text_uq`, and if nothing was inserted it looks up the job that won. Two workers saving the same job at once give one job |
| Writes | nothing new on the loser: no job row, but its `job_fetches` row is linked to the existing job and its `job_listings` row says which source showed it (this is "also on"). An existing job is never edited by a later posting |
| Result | **duplicates stop here.** One job, with a listing per source |
| Parked | near copies (text similarity, same title, close dates; "Berlin" against "Berlin, Germany"). The comparison functions are in `pipeline/dedupe.py` and tested, but not called. They come back after the main pipeline is done, once real data shows how many pairs the exact rule leaves |

### 4. Enrich company
| | |
|---|---|
| Who | LLM, only for companies seen for the first time |
| Reads | the company's website and About page |
| Writes | `companies.about`, `company_type`, `stage`, `company_size`, `founded_year`, `careers_url` |
| Rules | `stage` only for startups and scaleups, except `public` (any listed company). A 200-year-old private company gets no stage. Unknown values stay empty |

### 5. Extract skills
| | |
|---|---|
| Who | LLM + code |
| LLM | lists required and nice-to-have skills from the description |
| Code | maps each onto `skills` by name or alias. An unknown skill is added with a guessed parent (numpy → Python) |
| Writes | `job_skills` |

### 6. Classify
| | |
|---|---|
| Who | code, then LLM |
| Loads | the active prompt for jobs and its rules (`prompts`, `prompt_rules`) |
| Filters first | filter rules check facts (e.g. "requires German"). If one fires: a classification with `rejected_by_rule_id`, score 0, `is_match = false`, and no LLM call |
| LLM input | the job, company facts, `job_skill_match`, your preferences, guidance rules |
| LLM output | JSON: `is_match`, `score`, `result` (matched, easy gaps, missing, red flags, reason) |
| Writes | `classifications` (with `prompt_id`); job status → `classified` |

### 7. Review
| | |
|---|---|
| Who | you |
| Shows | `review_queue`: matches, borderline scores (e.g. 50-69) and a ~10% audit sample of rejected jobs |
| Card | score, reason, matched skills, easy gaps, missing skills, hours, work mode, "also on" (`job_card`) |
| You give | yes or no, plus a reason (required for a no) |
| Writes | `decisions`; job status → `reviewed` |

A yes on an audited (rejected) job counts as a missed job for that prompt, and flags the rule that rejected it.

### 8. Prepare
| | |
|---|---|
| Who | LLM + code, only after a yes |
| Order | `experience_ranking` ranks your experiences by how many of the job's skills they prove |
| LLM | writes the CV as JSON (headline, summary, chosen skills, chosen experiences with reworded bullets) and a cover letter |
| Cover letter | hook (a specific fact about the company from `about` or funding), 2-3 proof points tied to experiences, an honest line on easy gaps, availability. About 250-350 words |
| Rules | reword and reorder only, never invent. Use the job's wording where it's true. One page |
| Checks | the foreign keys reject any skill not in `my_skills` and any experience that doesn't exist |
| Writes | `resumes`, `resume_skills`, `resume_experiences`; a template renders the PDF |

### 9. Apply and track
| | |
|---|---|
| Who | you apply; the system records it |
| Writes | `applications` (linked to the exact CV version sent); job status → `applied` |
| Tracking | you update the status (interview, offer, rejected). `application_tracker` flags likely ghosting after ~21 days. Reading replies from iCloud automatically could come later |

---

## Manual intake: pasting a job

For a job you found yourself. It gets the same treatment as everything else.

| Step | Who | What happens |
|---|---|---|
| 1. Paste | you | a link or the job text, in a box on the review page |
| 2. Read | code / LLM | **link:** fetched and extracted like an ATS or careers page (LinkedIn links can't be fetched, so paste the text). **Text:** the LLM extracts title, company, location, hours and description. Saved under the `manual` source, with no `source_run` |
| 3. Same steps | code / LLM | Dedupe (as it is saved) → Enrich company → Extract skills → Classify (steps 3-6 of the jobs flow) |
| 4. Review | you | **always shown, whatever the score**, with the full card right away and **yes pre-selected**: pasting a job usually means you want it. Confirm with one tap, or switch to no and give a reason |

**Differences from scouted jobs**
- **Processed on paste:** it runs through the steps as soon as you paste it, never on a schedule, so the `manual` source is skipped by the trigger (step 0).
- **Already in the database:** the save finds the existing job and shows it, with your decision if you made one.
- **No link:** `canonical_url` stays empty, and the job is recognised by its description hash, company and place.
- **Stronger learning signal:** a pasted job you say yes to that the classifier scored low is a clear miss. It counts as a false negative for the active prompt and goes to the learner as evidence.

---

## Leads flow

For startups that just raised money and may hire before they post anything.

| Step | Who | What happens | Writes |
|---|---|---|---|
| 1. Fetch | code | new items from EU-Startups Funding and brutkasten RSS | `source_runs` |
| 2. Extract | LLM | which companies the article mentions and why. A round-up article can produce several leads | `companies` (find or create), `leads` |
| 3. Enrich | LLM | same as step 4 of the jobs flow | `companies` |
| 4. Classify | LLM | scored with the lead prompt (domain fit, stage, location, red flags, outreach angle) | `classifications` |
| 5. Review | you | yes or no, plus a reason | `decisions` |
| 6. Outreach | you | you contact them; the system logs it | `leads.history`, status `contacted` / `replied` |
| 7. Watch | code | the company's careers page becomes a source | `sources` |
| 8. Convert | code | when a job appears there, it goes through the jobs flow and is linked to the lead | `leads.job_id`, status `converted` |

---

## Learning loop

Runs after every ~10 new decisions, or once a day.

| Step | Who | What happens | Writes |
|---|---|---|---|
| 1. Propose | LLM (the learner) | reads recent decisions, their reasons and where the classifier disagreed with you; proposes rules with the decisions behind them | `learned_rules` (status `proposed`), `rule_evidence` |
| 2. Check | code | evidence exists, at least 3 decisions, not a duplicate of an existing rule | |
| 3. Approve | you | approve or reject each rule | `learned_rules.status` |
| 4. New prompt | code | approved rules go into a new prompt version | `prompts` (status `draft`), `prompt_rules` |
| 5. Regression test | code + LLM | the draft is rerun on items you've already decided | `classifications` |
| 6. Go live | code | if it misses no item you said yes to, it becomes active and the old one is retired; otherwise it stays a draft | `prompts.status` |

Health checks: `prompt_performance` (agreement, false positives, false negatives per prompt) and `rule_impact` (what each filter rejected that you'd have wanted).

---

## Cost and safety

- **LLM calls per new job:** about 2 (skills and classification), plus 1 per new company. Duplicates and filtered jobs cost almost nothing.
- **Every LLM output** is JSON, checked by code before it's saved.
- **Nothing is deleted.** Rejected jobs stay in the database, and some are audited.
- **Failures are visible:** `source_health` for sources, `extraction_failures` for postings, `rule_impact` for rules, `prompt_performance` for prompts.

## Schema changes this pipeline still needs

- add `company_id` to `sources` (nullable), so a careers page source stays linked to its company
- write the proposed views in `view.md`, starting with `review_queue` and `job_skill_match` (`source_health` is done)
