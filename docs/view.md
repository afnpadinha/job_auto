# Job Scout: database views

A view is a saved query that looks like a table. Views hold no data of their own: they're computed from the tables every time you read them, so they're never stale.

Status:
- **Implemented**: already in `db/schema.sql`
- **Proposed**: designed here, not in the schema yet

Priority:
- **Essential**: the app can't run without it
- **Useful**: makes daily use or decisions better
- **Nice to have**: insight, add when there's data

| View | Group | Status | Priority |
|---|---|---|---|
| `review_queue` | Daily use | Proposed | Essential |
| `job_card` | Daily use | Proposed | Useful |
| `application_tracker` | Daily use | Proposed | Useful |
| `lead_pipeline` | Daily use | Proposed | Useful |
| `job_skill_match` | Matching | Proposed | Essential |
| `experience_ranking` | Matching | Proposed | Useful |
| `weak_claims` | Matching | Proposed | Nice to have |
| `skill_demand` | Insight | Proposed | Nice to have |
| `source_value` | Insight | Proposed | Nice to have |
| `prompt_performance` | Insight | Implemented | Useful |
| `rule_impact` | Insight | Implemented | Useful |
| `source_health` | Health | Implemented | Essential |
| `extraction_failures` | Health | Proposed | Useful |

---

## 1. Daily use: feeding the review page

### `review_queue`
**Purpose:** everything waiting for your decision, in the order you should see it.

**Includes:**
- jobs and leads whose latest classification is a match
- borderline scores just below the threshold (e.g. 50-69)
- the audit sample: about 10% of rejected items, picked at random

**Excludes:** items you've already decided, archived jobs. Duplicates need no exclusion: a job we already have never gets a second row.

| Column | Meaning |
|---|---|
| item_type | job or lead |
| item_id | job or lead id |
| title / company | what you see first |
| score | latest classification score |
| bucket | `match`, `borderline` or `audit` |
| classified_at | when it was scored |

**Built from:** jobs, leads, classifications, decisions.
**Used by:** the review page's main list.
**Note:** the audit sample must be stable between page loads, so pick it with a deterministic rule (e.g. a hash of the item id), not `random()`.

### `job_card`
**Purpose:** one row per job with everything the review card shows, so the UI makes one query instead of six.

| Column | Meaning |
|---|---|
| job_id, title, company, location | basics |
| work_mode, employment_type, hours_min, hours_max | conditions; null shown as "not stated" |
| score, is_match, reason | latest classification |
| matched / easy_gaps / missing | from `job_skill_match` |
| also_on | other sources with a duplicate of this job |
| url, posted_at | links and freshness |

**Built from:** jobs, companies, classifications, job_skill_match, sources, duplicates in jobs.
**Used by:** the review card and the job detail page.

### `application_tracker`
**Purpose:** where every application stands.

| Column | Meaning |
|---|---|
| application_id, job title, company | what you applied to |
| status | applied, interview, offer, rejected, ghosted |
| applied_at, days_since_applied | timing |
| last_event_at | latest entry in `history` |
| likely_ghosted | true when status is still `applied` after ~21 days with no event |

**Built from:** applications, jobs, companies.
**Used by:** the applications page, and a reminder to follow up or mark as ghosted.

### `lead_pipeline`
**Purpose:** every lead and where outreach stands.

| Column | Meaning |
|---|---|
| lead_id, company, trigger_reason | what and why |
| score, is_match | latest lead classification |
| decision | your yes or no |
| status | new, contacted, replied, converted, dead |
| last_contact_at, days_since_contact | from `history` |

**Built from:** leads, companies, classifications, decisions.
**Used by:** the leads page.

---

## 2. Matching: used by the classifier and the CV generator

### `job_skill_match`
**Purpose:** for each job and profile, how the job's skills compare with yours. This is the explainable part of the score: "7/9 required, 1 easy gap (numpy), 1 missing (Kubernetes)".

| Column | Meaning |
|---|---|
| job_id, profile_id | the pair |
| required_total | required skills in the job |
| matched | required skills you have |
| easy_gaps | required skills you don't have but whose parent skill you do |
| missing | required skills you don't have at all |
| nice_matched | nice-to-have skills you have |
| coverage_pct | (matched + 0.5 × easy_gaps) / required_total |
| matched_names / gap_names / missing_names | arrays, for display and the prompt |

**Built from:** job_skills, my_skills, skills (`parent_skill_id` for easy gaps).
**Used by:** the classifier prompt (as input), `job_card`, the review page.
**Note:** the 0.5 weight for easy gaps is a starting guess, to be tuned.

### `experience_ranking`
**Purpose:** for each job, your experiences ranked by how many of its skills they prove. That's the order the tailored CV uses.

| Column | Meaning |
|---|---|
| job_id, profile_id, experience_id | the triple |
| title, type | which experience, work or project |
| n_matches | job skills this experience proves |
| matched_names | which ones |
| rank | 1 = put first on the CV |

**Built from:** job_skills, experience_skills, experiences, skills.
**Used by:** the CV generator.

### `weak_claims`
**Purpose:** skills you claim with nothing proving them. These are the ones an interviewer could catch you on.

| Column | Meaning |
|---|---|
| profile_id, skill_id, name, level | the claim |
| demanded_by | how many jobs ask for it (worth fixing first if high) |

**Built from:** my_skills, experience_skills, job_skills, skills.
**Used by:** you, when updating your CV.

---

## 3. Insight

### `skill_demand`
**Purpose:** which skills the market asks for, and whether you have them. Your "what to learn next" list.

| Column | Meaning |
|---|---|
| skill_id, name | the skill |
| demanded_all | how many jobs require it |
| demanded_liked | how many jobs you said yes to require it |
| have_it | whether it's in your `my_skills` |
| have_parent | whether you have its parent (an easy gap) |

Sort by `demanded_liked DESC` where `have_it` is false to get the skills that would open the most jobs you actually want.

**Built from:** job_skills, decisions, my_skills, skills.
**Used by:** you; possibly a page on the dashboard.

### `source_value`
**Purpose:** which sources are worth keeping.

| Column | Meaning |
|---|---|
| source | name |
| found | every job it showed |
| first_seen | jobs it showed before any other source |
| exclusive | jobs no other source had |
| liked | jobs you said yes to |

**Built from:** job_listings, sources, decisions. The query is already written in `database.md`, section 9.
**Used by:** you, when deciding which sources to switch off.

### `prompt_performance` (implemented)
**Purpose:** how well each prompt version agrees with you.

| Column | Meaning |
|---|---|
| prompt_id, target, version, status | which prompt |
| decided | items with your decision |
| agreement_pct | % where its verdict matched yours |
| false_positives | it said match, you said no (wasted your time) |
| false_negatives | it said no match, you said yes (missed jobs) |
| audited | rejected items you still reviewed |

**Built from:** prompts, classifications (latest per item per prompt), decisions.
**Used by:** the regression test before activating a prompt, and you.

### `rule_impact` (implemented)
**Purpose:** what each filter rule rejected, and how many of those you'd have wanted.

| Column | Meaning |
|---|---|
| rule_id, applies_to, rule, kind, status | which rule |
| rejected | items it rejected |
| rejected_but_liked | rejected items you said yes to in an audit; above 0 means the rule is wrong |

**Built from:** learned_rules, classifications (`rejected_by_rule_id`), decisions.
**Used by:** you, to spot and disable bad rules.

---

## 4. Health: used by the worker

### `source_health` (implemented)
**Purpose:** the state of every source, and whether it's time to fetch it again.

| Column | Meaning |
|---|---|
| source_id, name, method, active | which source |
| last_run_at | start of the latest run |
| last_success_at | start of the latest run that finished without an error |
| consecutive_failures | runs with an error since the last success (all of them if it never succeeded) |
| is_due | active, not a `paste` source, and `now() - last_run_at >= fetch_every` (or never run) |

`paste` sources are never due: a pasted job is processed when you paste it, not on a schedule.

**Built from:** sources, source_runs.
**Used by:** the scheduler (`SELECT * FROM source_health WHERE is_due`), and a warning on the review page when `consecutive_failures >= 3`.

### `extraction_failures`
**Purpose:** postings that couldn't be read, so none get silently lost.

| Column | Meaning |
|---|---|
| fetch_id, url, source | which posting, and the source of its latest run |
| extraction_attempts | tries so far |
| last_error | why it failed |
| fetched_at | when it was last fetched |

**Built from:** job_fetches (`extraction_status = 'failed'`), source_runs, sources. A row disappears when its posting is read, or when the 30-day cleanup removes it.
**Used by:** the retry step, and the "needs attention" list on the review page.
