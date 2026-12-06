# Job Scout: database reference

Postgres 16 with the `pg_trgm` extension. 23 tables, 3 views, 20 enums. The source of truth is `db/schema.sql`; this file explains it.

## The idea in one paragraph

Skills connect everything. Your CV is broken into **experiences** that prove **skills** you claim. Every **job** is broken into the skills it asks for. Comparing the two gives an explainable match score, and the same links decide which experiences go first on a tailored CV. The tables fall into four areas:

| Area | Tables | Role |
|---|---|---|
| **You** | profile, experiences, work_experiences, projects, skills, my_skills, experience_skills | your CV as data |
| **Market** | companies, sources, source_runs, jobs, job_skills, leads | what the scout finds |
| **Judgement and learning** | learned_rules, prompts, prompt_rules, classifications, decisions, rule_evidence | the LLM's opinion, yours, and what it learns |
| **Output** | resumes, resume_skills, resume_experiences, applications | tailored CVs and what you sent |

## Diagram

```mermaid
erDiagram
  PROFILE {
    int id PK
    text name
    text label
    jsonb contact
    jsonb preferences
    text summary
  }
  EXPERIENCES {
    int id PK
    int profile_id FK
    experience_type type
    text title
    text org
    date start_date
    date end_date
    jsonb bullets
  }
  WORK_EXPERIENCES {
    int experience_id PK
    employment_type employment_type
    work_mode work_mode
    text location
  }
  PROJECTS {
    int experience_id PK
    project_context context
    text repo_url
    text demo_url
    int team_size
  }
  SKILLS {
    int id PK
    int parent_skill_id FK
    text name UK
    text category
    text_array aliases
  }
  MY_SKILLS {
    int profile_id PK
    int skill_id PK
    skill_level level
    numeric years
  }
  EXPERIENCE_SKILLS {
    int experience_id PK
    int skill_id PK
    int profile_id FK
  }
  COMPANIES {
    int id PK
    text name
    text website
    text careers_url
    text about
    company_type company_type
    company_stage stage
    company_size company_size
    int founded_year
    jsonb funding
  }
  LEADS {
    int id PK
    int company_id FK
    int job_id FK
    int source_id FK
    int source_run_id FK
    text source_url
    timestamptz discovered_at
    text trigger_reason
    lead_status status
    jsonb history
  }
  JOBS {
    int id PK
    int company_id FK
    text apply_url UK
    text title
    text location
    work_mode work_mode
    employment_type employment_type
    int hours_min
    int hours_max
    text description
    text description_hash
    timestamptz posted_at
    job_status status
    timestamptz created_at
    timestamptz updated_at
  }
  JOB_FETCHES {
    int id PK
    int source_run_id FK
    int job_id FK
    text url UK
    jsonb raw
    timestamptz fetched_at
    extraction_status extraction_status
    int extraction_attempts
    text last_error
  }
  JOB_LISTINGS {
    int id PK
    int source_id FK
    int job_id FK
    text listing_url
    timestamptz first_seen
    timestamptz last_seen
  }
  SOURCES {
    int id PK
    text name UK
    source_kind kind
    fetch_method method
    text base_url
    interval fetch_every
    bool active
  }
  SOURCE_RUNS {
    int id PK
    int source_id FK
    timestamptz started_at
    int found
    int new
    int failed
    text error
  }
  JOB_SKILLS {
    int job_id PK
    int skill_id PK
    importance importance
  }
  CLASSIFICATIONS {
    int id PK
    int job_id FK
    int lead_id FK
    int profile_id FK
    int prompt_id FK
    bool is_match
    int score
    jsonb result
    int rejected_by_rule_id FK
    text model
    timestamptz created_at
  }
  DECISIONS {
    int id PK
    int job_id FK
    int lead_id FK
    decision decision
    text reason
    timestamptz decided_at
  }
  LEARNED_RULES {
    int id PK
    target_type applies_to
    text rule
    rule_kind kind
    rule_status status
    timestamptz created_at
    timestamptz activated_at
  }
  RULE_EVIDENCE {
    int rule_id PK
    int decision_id PK
  }
  RESUMES {
    int id PK
    int job_id FK
    int profile_id FK
    jsonb content
    text cover_letter
    int version
  }
  RESUME_SKILLS {
    int resume_id PK
    int skill_id PK
    int profile_id FK
    int position
  }
  RESUME_EXPERIENCES {
    int resume_id PK
    int experience_id PK
    int profile_id FK
    int position
    jsonb bullets
  }
  APPLICATIONS {
    int id PK
    int job_id FK
    int resume_id FK
    timestamptz applied_at
    application_status status
    jsonb history
  }
  PROMPTS {
    int id PK
    target_type target
    text version UK
    text template
    prompt_status status
    timestamptz created_at
    timestamptz activated_at
  }
  PROMPT_RULES {
    int prompt_id PK
    int rule_id PK
    target_type target
  }
  PROFILE ||--o{ EXPERIENCES : "has"
  EXPERIENCES ||--o| WORK_EXPERIENCES : "is a"
  EXPERIENCES ||--o| PROJECTS : "is a"
  PROFILE ||--o{ MY_SKILLS : "has"
  PROFILE ||--o{ CLASSIFICATIONS : "scored for"
  PROFILE ||--o{ RESUMES : "base for"
  SKILLS ||--o{ MY_SKILLS : "held as"
  SKILLS |o--o{ SKILLS : "parent of"
  EXPERIENCES ||--o{ EXPERIENCE_SKILLS : "proves"
  MY_SKILLS ||--o{ EXPERIENCE_SKILLS : "proven by"
  SKILLS ||--o{ JOB_SKILLS : "needed by"
  JOBS ||--o{ JOB_SKILLS : "requires"
  JOBS |o--o{ JOBS : "duplicate of"
  COMPANIES ||--o{ JOBS : "posts"
  COMPANIES ||--o{ LEADS : "flagged as"
  JOBS |o--o{ LEADS : "converted into"
  SOURCES ||--o{ SOURCE_RUNS : "checked in"
  SOURCE_RUNS |o--o{ JOBS : "found"
  SOURCES ||--o{ JOBS : "posted on"
  SOURCE_RUNS |o--o{ JOB_FETCHES : "fetched in"
  JOBS |o--o{ JOB_FETCHES : "read from"
  SOURCES ||--o{ JOB_LISTINGS : "shown on"
  JOBS ||--o{ JOB_LISTINGS : "listed as"
  SOURCES ||--o{ LEADS : "reported by"
  SOURCE_RUNS |o--o{ LEADS : "found"
  JOBS |o--o{ CLASSIFICATIONS : "gets"
  LEADS |o--o{ CLASSIFICATIONS : "gets"
  JOBS |o--o| DECISIONS : "you decide"
  LEADS |o--o| DECISIONS : "you decide"
  LEARNED_RULES ||--o{ RULE_EVIDENCE : "learned from"
  DECISIONS ||--o{ RULE_EVIDENCE : "supports"
  JOBS ||--o{ RESUMES : "tailored for"
  JOBS ||--o| APPLICATIONS : "applied to"
  RESUMES ||--o| APPLICATIONS : "sent with"
  RESUMES ||--o{ RESUME_SKILLS : "lists"
  MY_SKILLS ||--o{ RESUME_SKILLS : "shown in"
  RESUMES ||--o{ RESUME_EXPERIENCES : "includes"
  EXPERIENCES ||--o{ RESUME_EXPERIENCES : "shown in"
  PROMPTS ||--o{ PROMPT_RULES : "includes"
  LEARNED_RULES ||--o{ PROMPT_RULES : "part of"
  PROMPTS ||--o{ CLASSIFICATIONS : "produced"
  LEARNED_RULES |o--o{ CLASSIFICATIONS : "rejected"
```

## Notation used below

| Mark | Meaning |
|---|---|
| **PK** | primary key |
| **FK → x** | foreign key to table x |
| **UQ** | unique |
| **NN** | not null |
| *(composite)* | the key spans several columns together |

---

## 1. Enums

Fixed lists. Postgres rejects any value not listed. Add a value with `ALTER TYPE name ADD VALUE 'x';` (values can't easily be removed).

| Enum | Values | Used in |
|---|---|---|
| `work_mode` | onsite, hybrid, remote | jobs, work_experiences |
| `employment_type` | full_time, part_time, internship, working_student, freelance | jobs, work_experiences |
| `job_status` | needs_text, new, classified, reviewed, applied, archived | jobs |
| `decision` | yes, no | decisions |
| `importance` | required, nice_to_have | job_skills |
| `application_status` | applied, interview, offer, rejected, ghosted | applications |
| `lead_status` | new, contacted, replied, converted, dead | leads |
| `skill_level` | basic, intermediate, advanced | my_skills |
| `experience_type` | work, project, education | experiences, work_experiences, projects |
| `project_context` | personal, university, freelance | projects |
| `source_kind` | job_board, news, careers_page, manual | sources |
| `fetch_method` | api, rss, scrape, email, ats, paste | sources |
| `target_type` | job, lead | learned_rules, prompts, prompt_rules |
| `company_type` | startup, scaleup, corporate, agency, public_sector, nonprofit | companies |
| `company_stage` | pre_seed, seed, series_a, series_b, series_c_plus, bootstrapped, public | companies |
| `company_size` | 1_10, 11_50, 51_200, 201_1000, 1000_plus | companies |
| `rule_kind` | filter, guidance | learned_rules |
| `rule_status` | proposed, active, disabled | learned_rules |
| `prompt_status` | draft, active, retired | prompts |
| `run_error_type` | http_error, blocked, timeout, network, bad_response, other | source_runs |
| `extraction_status` | pending, done, failed | job_fetches |

---

## 2. You: profile, experiences, skills

### `profile`
The root. One row per CV variant (e.g. "AI engineer", "data analyst"). Everything personal points here.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| name | text | NN | your name |
| label | text | NN, UQ | which CV variant this is |
| contact | jsonb | NN, default `{}` | email, phone, links |
| preferences | jsonb | NN, default `{}` | locations, wanted hours, deal-breakers |
| summary | text | | short pitch, used in cover letters |
| created_at, updated_at | timestamptz | NN | `updated_at` kept current by a trigger |

**Relationships:** one profile has many `experiences`, `my_skills`, `classifications`, `resumes`.

### `experiences`
Your master CV split into units. Parent of `work_experiences` and `projects`.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| profile_id | bigint | NN, FK → profile | owner |
| type | experience_type | NN | work, project or education |
| title | text | NN | role or project name |
| org | text | | employer or university; null for personal projects |
| start_date, end_date | date | end ≥ start | `end_date` null = ongoing |
| bullets | jsonb | NN, default `[]` | original achievement lines, never rewritten |
| created_at, updated_at | timestamptz | NN | |

Extra unique keys `(id, type)` and `(id, profile_id)` exist only so child and link tables can point at those pairs.

**Relationships:** belongs to one `profile`. Has zero or one `work_experiences` or `projects` row. Has many `experience_skills` and `resume_experiences`.

### `work_experiences`
Job-only details. Child of `experiences` for type `work`.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| experience_id | bigint | PK | same id as the parent experience |
| type | experience_type | NN, must be `work` | fixed value used by the FK |
| employment_type | employment_type | | full_time, internship... |
| work_mode | work_mode | | onsite, hybrid, remote |
| location | text | | |

**FK** `(experience_id, type)` → `experiences(id, type)`: you can't attach work details to an experience that is a project.

### `projects`
Project-only details. Child of `experiences` for type `project`.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| experience_id | bigint | PK | same id as the parent experience |
| type | experience_type | NN, must be `project` | fixed value used by the FK |
| context | project_context | | personal, university, freelance |
| repo_url, demo_url | text | | links shown on the CV |
| team_size | smallint | ≥ 1 | 1 = solo |

**FK** `(experience_id, type)` → `experiences(id, type)`.

### `skills`
The dictionary. Every skill exists once.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| parent_skill_id | bigint | FK → skills, ≠ id | hierarchy: numpy → Python |
| name | text | NN, UQ case-insensitive | canonical name |
| category | text | | language, library, tool, domain... |
| aliases | text[] | NN, default `{}`, GIN index | other spellings: {Postgres, PG} |

**Relationships:** each skill has zero or one parent and zero or many children. Used by `my_skills` and `job_skills`.

**Matching with the hierarchy:** exact skill = full credit, only the parent = partial credit (an "easy gap"), neither = missing.

### `my_skills`
Which skills a profile claims, and how well.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| profile_id | bigint | PK *(composite)*, FK → profile | |
| skill_id | bigint | PK *(composite)*, FK → skills | |
| level | skill_level | NN, default intermediate | |
| years | numeric(4,1) | ≥ 0 | optional |

**Relationships:** links `profile` and `skills` (many-to-many). Parent of `experience_skills` and `resume_skills`, so proof and CVs can only use skills you claim.

### `experience_skills`
Proof: which experience shows which of your skills.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| experience_id | bigint | PK *(composite)* | |
| skill_id | bigint | PK *(composite)* | |
| profile_id | bigint | NN | |

- **FK** `(profile_id, skill_id)` → `my_skills`: no proof for a skill you don't claim.
- **FK** `(experience_id, profile_id)` → `experiences(id, profile_id)`: the experience must belong to the same profile.

A claimed skill with no rows here is a weak claim, one an interviewer could catch you on.

---

## 3. The market: companies, sources, jobs, leads

### `companies`
Facts about a company only. Your pursuit of it lives in `leads`.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| name | text | NN, UQ case-insensitive | |
| website, careers_url | text | | where to look |
| aliases | text[] | NN, default `{}` | every other name the company is known by, e.g. "Keywords Intl1" on one board and "Keywords Studios" on another. `name` stays the first name seen. No name or alias may belong to two companies, ignoring case and outer spaces, nor appear twice in one company's own list, and an alias cannot be empty: trigger `companies_names_unique` refuses it (a unique index cannot do this for the elements of an array). The trigger takes an advisory lock per name until the transaction ends, so two transactions adding the same name run one after the other. A name equal to another company's *name* is left to `companies_name_lower_uq`, so `INSERT ... ON CONFLICT DO NOTHING` still works |
| about | text | | fetched site text, used for cover letter hooks |
| company_type | company_type | indexed | startup, scaleup, corporate, agency... |
| stage | company_stage | a stage other than `public` needs `company_type` startup or scaleup (an empty type is refused); `public` is allowed for any company | funding stage; null for private established companies. Whoever sets a stage sets the type in the same step. Only clear contradictions are refused: a startup is never `series_c_plus`, a scaleup is never `pre_seed` or `seed`. `series_a`, `series_b` and `bootstrapped` fit both types |
| company_size | company_size | | headcount range |
| founded_year | smallint | 1000-2100 | |
| funding | jsonb | NN, default `[]` | `[{round, amount, date, source}]` |
| created_at, updated_at | timestamptz | NN | |

The type fields are filled by the LLM from the website and funding news, and stay null when unknown. Startup or not is a column, not a separate table, because it changes over time (startup → scale-up → corporate) and moving rows between tables would break the foreign keys. `agency` is separate because recruiting agencies post many jobs that aren't theirs.

**Relationships:** has many `jobs` and many `leads`.

### `sources`
The scout's to-do list: every place it checks, and how. The worker reads the active rows each run.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| name | text | NN, UQ | e.g. `arbeitnow`; matches the parser module name |
| kind | source_kind | NN | job_board, news, careers_page, manual |
| method | fetch_method | NN | api, rss, scrape, email, ats, paste |
| base_url | text | NN | |
| fetch_every | interval | NN, default 6 hours | how often to check |
| active | boolean | NN, default true | switch off without deleting history |
| created_at | timestamptz | NN | |

**Relationships:** has many `source_runs`, `jobs`, `leads`.

### `source_runs`
The logbook: one row each time a source is checked.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| source_id | bigint | NN, FK → sources | |
| started_at, finished_at | timestamptz | | |
| found, new, failed | integer | NN, default 0 | counts for the run |
| error | text | set together with `error_type` | the readable reason the whole run failed, e.g. "HTTP 503 from arbeitnow" |
| error_type | run_error_type | set together with `error` | the category of the failure, for counting errors per source |

`blocked` means 403 or 429: the site refuses the scout. Counting `error_type` per source over a month shows which sources keep failing and why, for example a site that has been down for weeks and should be replaced.

Unique `(id, source_id)` lets jobs and leads check that their run and source agree.

A source can have only **one unfinished run** (`finished_at` empty) at a time: a unique index on `source_id` where `finished_at IS NULL`. The open row is the lock. A worker claims a source by inserting its run row before fetching, and the database rejects a second worker's insert, so two workers can never fetch the same source at once. The row stays open until `finish_run` closes it. If a worker crashes, the row would stay open and block its source, so a run left open for more than 12 minutes is closed as failed: `error` "abandoned: run was still open after 12 minutes", `error_type` `other`.

**Used for:** scheduling (last run vs `fetch_every`), health ("3 failed runs in a row") and tracing which run found a job. The view `source_health` computes both; see `view.md`.

### `jobs`
One row per **job**. The same job seen on two boards, or on a board and on the company's own page, is one row. Where it was shown is in `job_listings`, and what we fetched is in `job_fetches`, so this table holds only the job itself.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| company_id | bigint | NN, FK → companies | |
| apply_url | text | UQ | the link you **apply with**. It starts as the page on the first board that showed the job, and the **best link wins**: once we find the company's own page (or its job system), that page replaces it. Null only for pasted text without a link. Unique, so a job found on the company's page exists once. The board links that were replaced are not lost: they stay in `job_fetches.url` and `job_listings.listing_url` |
| title | text | NN | |
| location | text | | |
| work_mode | work_mode | | |
| employment_type | employment_type | | |
| hours_min, hours_max | smallint | 1-80, min ≤ max | weekly hours range; null if not stated |
| description | text | trigram index | plain text with line breaks; any HTML is converted before saving, and the original stays in `job_fetches.raw`. Null only while `status = needs_text` |
| description_hash | text | | hash of the cleaned description (lowercase, punctuation and extra spaces removed). Present exactly when `description` is |
| posted_at | timestamptz | | |
| status | job_status | NN, default new | pipeline position |
| created_at | timestamptz | NN, default now | |
| updated_at | timestamptz | NN, default now | set by a trigger on every update |

- **Checks:** a job needs its `description`, except when `status = needs_text`. The hash and the description are both present or both missing.
- A job that has fetches cannot be deleted (`job_fetches.job_id` has no cascade). Its listings go with it.

**The same job twice.** A unique index on `(company_id, description_hash, lower(btrim(coalesce(location, ''))))` makes the database refuse a second row with the same text at the same company and place. A job is also unique by `apply_url`. `save_posting` does not check first and then insert: it inserts with `ON CONFLICT DO NOTHING`, so two workers can never both add the same job, and the loser attaches its posting to the job that won. Rules of this exact match:
- The text is compared as the hash, so case, punctuation and spacing do not make a different job.
- The place is compared without case and edge spaces, and a missing place counts as an empty one. "Berlin" and "Berlin, Germany" are **different** places here: when unsure, keep two jobs.
- A job with no text yet (`needs_text`, null hash) is never compared.
- A known link is the same job whatever the text now says, and an existing job is never edited by a later posting.

**Not built yet: near copies.** Text similarity (`pg_trgm`, kept as an index), the same title and a close date would catch a copy with one extra line, and "Berlin" against "Berlin, Germany". The comparison functions exist in `pipeline/dedupe.py` and are tested, but nothing calls them. They come back after the main pipeline is done, when real data shows how many pairs the exact check leaves. Until then such pairs are separate jobs.

**Status flow:** `needs_text` → `new` → `classified` → `reviewed` → `applied` → `archived`. `needs_text` means we know the job (title, company) but not its text yet: the pipeline keeps looking for it and asks you if it can't find it. Once the text arrives the job becomes `new`. `archived` can happen at any point. A posting that could not be read is not a job at all: it is a `failed` row in `job_fetches`. The status is updated in the same transaction as the row that causes the change.

**Relationships:** belongs to one company. Has many `job_listings` (one per source and link) and many `job_fetches`. Has many `job_skills`, `classifications`, `resumes`. Has zero or one `decisions` row and zero or one `applications` row. Can be the job a lead converted into.

### `job_fetches`
Staging: one row per **individual posting** we fetched, saved exactly as it arrived, before it is read. The job it becomes is filled in afterwards.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| source_run_id | bigint | FK → source_runs | the latest run that fetched it; null if pasted by hand |
| job_id | bigint | FK → jobs | the job it became; empty until then, and stays empty if the posting can't be read |
| url | text | UQ | the posting's link on its source; null only for pasted text without a link |
| raw | jsonb | NN | original payload or `{"html": ...}` |
| fetched_at | timestamptz | NN | |
| extraction_status | extraction_status | NN, default pending | `pending` = not read yet, `done` = read, `failed` = could not be read |
| extraction_attempts | smallint | NN, default 0 | retry counter |
| last_error | text | | |

- **Check:** `extraction_status = done` needs a `job_id`: a posting that was read has become a job.
- **Seeing the same posting again** updates its row (one row per `url`), it does not add another.
- A job that has fetches, or a run that has fetches, cannot be deleted while those fetch rows exist (no cascade).
- **This table is cleaned for maintenance:** every row whose `fetched_at` is more than 30 days old is deleted, whatever its `extraction_status` (`done`, `failed` or `pending`). A failed posting is therefore retried for at most 30 days after it was last fetched. The cleanup is a routine that runs by itself in the worker loop; how often is still open. What the pipeline remembers for good lives elsewhere: the job and `job_listings` (a posting whose fetch row was cleaned is still recognised by its listing).
- Index on `(fetched_at)` where `extraction_status <> done` is the retry queue.
- **Written by `save_posting` and `save_failure`** next to the job, in the same savepoint. A readable posting is `done` and linked to its job (`extraction_attempts` keeps the failed tries before it). An unreadable one is `failed`, linked to no job, and every failed read of the same `url` adds 1 to `extraction_attempts`; a failure never downgrades a row that is `done`. Seeing the same `url` again updates the row: the run, the raw payload and `fetched_at`. Postings and failures without a link have no `url` to match, so each one adds a row until the cleanup.
- An unreadable posting never creates a job. A posting that turns out to be a job we already have (same text, company and place) is `done` and linked to that job, so one job can have several fetches.

**Relationships:** belongs to zero or one `source_runs` row and zero or one `jobs` row. A job has zero or many fetches.

### `job_listings`
Where each source showed a job and when we saw it.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| source_id | bigint | NN, FK → sources | the source that showed it |
| job_id | bigint | NN, FK → jobs, cascade | the job |
| listing_url | text | NN | the job's link on that source |
| first_seen | timestamptz | NN, default now | |
| last_seen | timestamptz | NN, default now, ≥ `first_seen` | moves forward each time the source shows it again |

- **Unique** `(source_id, listing_url)`: one link is stored once per source.
- One job can be listed on many sources. Feeds "also on".
- **Written by `save_posting`** when a posting has a link. Seeing the link again sets `last_seen` to the later of its old value and now, so it never falls before `first_seen` even when a slow worker's transaction started before the listing was created.

**Relationships:** belongs to one source and one job.

### `job_skills`
What each job asks for. Extracted by the LLM and mapped onto `skills`.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| job_id | bigint | PK *(composite)*, FK → jobs | |
| skill_id | bigint | PK *(composite)*, FK → skills | the skill must exist first |
| importance | importance | NN, default required | required or nice_to_have |

### `leads`
A reason to approach a company before it posts a job, e.g. a funding round. A company can be a lead several times, once per event.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| company_id | bigint | NN, FK → companies | |
| source_id | bigint | NN, FK → sources | news site that reported it |
| source_run_id | bigint | | which run found it |
| source_url | text | NN | the article |
| discovered_at | timestamptz | NN | |
| trigger_reason | text | NN | "Series A, EUR 5M, building LLM agents" |
| status | lead_status | NN, default new | outreach progress |
| history | jsonb | NN, default `[]` | outreach timeline `[{at, channel, contact, note}]` |
| job_id | bigint | FK → jobs | the posting it turned into |

- **Unique** `(company_id, source_url)`: one article can mention several companies, but each company only once.
- **Check:** `status = converted` requires `job_id`.
- **FK** `(source_run_id, source_id)` → `source_runs(id, source_id)`.

Scored in `classifications`, judged in `decisions`, just like a job.

---

## 4. Judgement and learning: rules, prompts, the LLM's opinion and yours

How the pieces fit: the **learner** (an LLM step) turns your decisions into `learned_rules`. Rules you approve go into a new version in `prompts`, with a snapshot in `prompt_rules`. Every `classifications` row points to the prompt that produced it. Your `decisions` are compared against those classifications, which is how each prompt and rule is measured.

### `learned_rules`
What the learner has learned from your decisions. Every ~10 decisions it reads your reasons and the cases where the classifier disagreed with you, and proposes rules. Code validates each proposal (the evidence exists, at least 3 decisions, not a duplicate) and saves it as `proposed`. Only rules you approve reach the classifier.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| applies_to | target_type | NN | job or lead classifier |
| rule | text | NN | plain words: "Reject jobs that require German" |
| kind | rule_kind | NN | `filter` = code rejects before the LLM; `guidance` = added to the prompt |
| status | rule_status | NN, default proposed | |
| created_at | timestamptz | NN | |
| activated_at | timestamptz | required unless proposed | when you approved it |

Unique `(id, applies_to)` is the target for `prompt_rules`. Partial index on active rules per target.

### `prompts`
Every version of the classifier prompt, saved in full.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| target | target_type | NN | job or lead classifier |
| version | text | NN, UQ | e.g. `job-v3` |
| template | text | NN | the full prompt text |
| status | prompt_status | NN, default draft | |
| created_at | timestamptz | NN | |
| activated_at | timestamptz | required unless draft | |

- **Partial unique index:** only one `active` prompt per target.
- **Regression test:** a draft is rerun on items you've already decided. If it would reject anything you said yes to, it stays a draft.

### `prompt_rules`
Snapshot of which rules were part of each prompt version.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| prompt_id | bigint | PK *(composite)* | |
| rule_id | bigint | PK *(composite)* | |
| target | target_type | NN | |

- **FK** `(prompt_id, target)` → `prompts(id, target)`
- **FK** `(rule_id, target)` → `learned_rules(id, applies_to)`: a job prompt can only include job rules.

### `classifications`
The LLM's verdict on a job **or** a lead. Many per item, one per profile per prompt run.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| job_id | bigint | FK → jobs | |
| lead_id | bigint | FK → leads | |
| profile_id | bigint | NN, FK → profile | CV variant it was scored against |
| prompt_id | bigint | NN, FK → prompts | exact prompt and rules used |
| is_match | boolean | NN | |
| score | smallint | NN, 0-100 | |
| result | jsonb | NN | job: `{matched, easy_gaps, missing, red_flags, reason}`; lead: `{domain_match, stage, red_flags, angle, reason}` |
| rejected_by_rule_id | bigint | FK → learned_rules | the filter that rejected it before the LLM, if any |
| model | text | | which LLM; null when a filter decided |
| created_at | timestamptz | NN | |

**Checks:** exactly one of `job_id` and `lead_id` is set, and a filter rejection must have `is_match = false` and `score = 0`.

### `decisions`
Your verdict on a job **or** a lead. At most one per item.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| job_id | bigint | UQ, FK → jobs | |
| lead_id | bigint | UQ, FK → leads | |
| decision | decision | NN | yes or no |
| reason | text | required for a no | why you decided |
| decided_at | timestamptz | NN | |

**Checks:** exactly one of `job_id` and `lead_id` is set, and a `no` must have a `reason`.

A decision on something the classifier **rejected** is an audit. About 10% of rejected items, plus borderline scores, still reach your review, so missed jobs get measured.

### `rule_evidence`
Why a rule exists: the decisions it was learned from.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| rule_id | bigint | PK *(composite)*, FK → learned_rules | |
| decision_id | bigint | PK *(composite)*, FK → decisions | |

### View `prompt_performance`
Per prompt, computed live from the latest classification per item:

| Column | Meaning |
|---|---|
| decided | items with your decision |
| agreement_pct | % where the prompt's verdict matched yours |
| false_positives | it said match, you said no (wasted time) |
| false_negatives | it said no match, you said yes (missed jobs) |
| audited | rejected items you still reviewed |

### View `rule_impact`
Per rule: how many items it rejected (`rejected`) and how many of those you said yes to (`rejected_but_liked`). Anything above 0 means the rule is wrong.

---

## 5. Output: tailored CVs and applications

### `resumes`
One tailored CV and cover letter per job, versioned.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| job_id | bigint | NN, FK → jobs | |
| profile_id | bigint | NN, FK → profile | base CV variant |
| version | integer | NN, default 1 | |
| content | jsonb | NN | free text only: `{headline, summary}` |
| cover_letter | text | | |
| created_at | timestamptz | NN | |

Unique `(job_id, profile_id, version)`. Extra unique keys `(id, profile_id)` and `(id, job_id)` are targets for the tables below.

### `resume_skills`
Which of your skills a CV lists, in order.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| resume_id | bigint | PK *(composite)* | |
| skill_id | bigint | PK *(composite)* | |
| profile_id | bigint | NN | |
| position | smallint | NN | order on the CV |

- **FK** `(resume_id, profile_id)` → `resumes(id, profile_id)`
- **FK** `(profile_id, skill_id)` → `my_skills`: a CV can't list a skill you don't claim.

### `resume_experiences`
Which experiences a CV shows, in order, with bullets reworded for that job.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| resume_id | bigint | PK *(composite)* | |
| experience_id | bigint | PK *(composite)* | |
| profile_id | bigint | NN | |
| position | smallint | NN | order on the CV |
| bullets | jsonb | NN, default `[]` | reworded lines; originals stay in `experiences` |

- **FK** `(resume_id, profile_id)` → `resumes(id, profile_id)`
- **FK** `(experience_id, profile_id)` → `experiences(id, profile_id)`: only real experiences of the same profile.

### `applications`
What you actually sent, and what happened next. One per job.

| Column | Type | Constraints | Meaning |
|---|---|---|---|
| id | bigint | PK | |
| job_id | bigint | NN, UQ, FK → jobs | |
| resume_id | bigint | NN | the exact CV version sent |
| applied_at | timestamptz | NN | |
| status | application_status | NN, default applied | |
| history | jsonb | NN, default `[]` | `[{status, at, note}]` |

**FK** `(resume_id, job_id)` → `resumes(id, job_id)`: the CV sent must be one made for this job.

---

## 6. Relationships at a glance

| From | To | Cardinality | How |
|---|---|---|---|
| profile | experiences | 1 → many | `experiences.profile_id` |
| profile | my_skills | 1 → many | `my_skills.profile_id` |
| profile | classifications | 1 → many | `classifications.profile_id` |
| profile | resumes | 1 → many | `resumes.profile_id` |
| experiences | work_experiences | 1 → 0..1 | shared key + type |
| experiences | projects | 1 → 0..1 | shared key + type |
| skills | skills | 1 parent → many children | `parent_skill_id` |
| skills | my_skills | 1 → many | `my_skills.skill_id` |
| my_skills | experience_skills | 1 → many | `(profile_id, skill_id)` |
| experiences | experience_skills | 1 → many | `(experience_id, profile_id)` |
| skills | job_skills | 1 → many | `job_skills.skill_id` |
| jobs | job_skills | 1 → many | `job_skills.job_id` |
| companies | jobs | 1 → many | `jobs.company_id` |
| companies | leads | 1 → many | `leads.company_id` |
| sources | source_runs | 1 → many | `source_runs.source_id` |
| sources | jobs / leads | 1 → many | `source_id` |
| source_runs | jobs / leads | 0..1 → many | `(source_run_id, source_id)` |
| source_runs | job_fetches | 0..1 → many | `job_fetches.source_run_id` |
| jobs | job_fetches | 0..1 → many | `job_fetches.job_id` |
| sources | job_listings | 1 → many | `job_listings.source_id` |
| jobs | job_listings | 1 → many | `job_listings.job_id` |
| jobs | leads | 0..1 → many | `leads.job_id` (conversion) |
| jobs / leads | classifications | 1 → many | `job_id` or `lead_id` |
| jobs / leads | decisions | 1 → 0..1 | `job_id` or `lead_id`, unique |
| prompts | prompt_rules | 1 → many | `(prompt_id, target)` |
| learned_rules | prompt_rules | 1 → many | `(rule_id, target)` |
| prompts | classifications | 1 → many | `classifications.prompt_id` |
| learned_rules | classifications | 0..1 → many | `rejected_by_rule_id` |
| learned_rules | rule_evidence | 1 → many | `rule_evidence.rule_id` |
| decisions | rule_evidence | 1 → many | `rule_evidence.decision_id` |
| jobs | resumes | 1 → many | `resumes.job_id` |
| resumes | resume_skills | 1 → many | `(resume_id, profile_id)` |
| my_skills | resume_skills | 1 → many | `(profile_id, skill_id)` |
| resumes | resume_experiences | 1 → many | `(resume_id, profile_id)` |
| experiences | resume_experiences | 1 → many | `(experience_id, profile_id)` |
| jobs | applications | 1 → 0..1 | `applications.job_id`, unique |
| resumes | applications | 1 → 0..1 | `(resume_id, job_id)` |

---

## 7. Design rules that hold across the schema

1. **Relational for what you count, compare and join; JSONB for what you store and read whole.** Skills and every link are tables. Preferences, bullets, raw payloads, LLM output and timelines are JSONB.
2. **Composite foreign keys enforce honesty.** Proof, CV skills and CV experiences can only point at things you actually claim or did, for the same profile.
3. **Nothing important gets overwritten.** Classifications carry a `prompt_version`, resumes a `version`, and original bullets stay untouched.
4. **The LLM's opinion and yours are separate tables,** for jobs and leads alike.
5. **Learning is stored, visible and approved.** Learned rules link to their evidence and only take effect after your approval.
6. **Every score traces back to its prompt,** and every prompt and filter is measured against your decisions, including audits of rejected jobs.
7. **Enums for every fixed list.**

## 8. Known open points

- `decisions.reason` is free text, with no table defining the allowed reason codes.

## 9. Example: which source is worth it?

```sql
WITH l AS (
  SELECT job_id, source_id,
         rank()  OVER (PARTITION BY job_id ORDER BY first_seen) AS place,    -- 1 = showed the job first
         count(*) OVER (PARTITION BY job_id)                    AS n_sources  -- how many sources show it
  FROM job_listings
)
SELECT s.name,
       count(*)                                   AS found,       -- every job it showed
       count(*) FILTER (WHERE l.place = 1)        AS first_seen,  -- it showed the job first
       count(*) FILTER (WHERE l.n_sources = 1)    AS exclusive,   -- no other source had it
       count(*) FILTER (WHERE d.decision = 'yes') AS liked        -- jobs you said yes to
FROM l
JOIN sources s ON s.id = l.source_id
LEFT JOIN decisions d ON d.job_id = l.job_id
GROUP BY s.name
ORDER BY liked DESC, exclusive DESC;
```
