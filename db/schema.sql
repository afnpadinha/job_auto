-- =====================================================================
-- Job Scout: database schema (Postgres 16+)
-- Runs once, automatically, when the Postgres container starts with an
-- empty volume. To re-run: docker compose down -v && docker compose up -d
-- =====================================================================


-- Trigram similarity, used to spot the same job posted on two boards.
CREATE EXTENSION IF NOT EXISTS pg_trgm;


-- ---------------------------------------------------------------------
-- 1. Enums: fixed lists. Postgres rejects any value not listed here.
--    Add a value later with: ALTER TYPE work_mode ADD VALUE 'x';
-- ---------------------------------------------------------------------
CREATE TYPE work_mode          AS ENUM ('onsite', 'hybrid', 'remote');
CREATE TYPE employment_type    AS ENUM ('full_time', 'part_time', 'internship', 'working_student', 'freelance');
-- needs_text: we know the job (title, company) but not its text yet; the pipeline keeps looking for it.
-- A posting that could not be read is not a job: it is a failed row in job_fetches.
CREATE TYPE job_status         AS ENUM ('needs_text', 'new', 'classified', 'reviewed', 'applied', 'archived');
CREATE TYPE decision           AS ENUM ('yes', 'no');
CREATE TYPE importance         AS ENUM ('required', 'nice_to_have');
CREATE TYPE application_status AS ENUM ('applied', 'interview', 'offer', 'rejected', 'ghosted');
CREATE TYPE lead_status        AS ENUM ('new', 'contacted', 'replied', 'converted', 'dead');
CREATE TYPE skill_level        AS ENUM ('basic', 'intermediate', 'advanced');
CREATE TYPE experience_type    AS ENUM ('work', 'project', 'education');
CREATE TYPE project_context    AS ENUM ('personal', 'university', 'freelance');
CREATE TYPE source_kind        AS ENUM ('job_board', 'news', 'careers_page', 'manual');
CREATE TYPE fetch_method       AS ENUM ('api', 'rss', 'scrape', 'email', 'ats', 'paste');
CREATE TYPE target_type        AS ENUM ('job', 'lead');
CREATE TYPE company_type       AS ENUM ('startup', 'scaleup', 'corporate', 'agency', 'public_sector', 'nonprofit');
CREATE TYPE company_stage      AS ENUM ('pre_seed', 'seed', 'series_a', 'series_b', 'series_c_plus', 'bootstrapped', 'public');
CREATE TYPE company_size       AS ENUM ('1_10', '11_50', '51_200', '201_1000', '1000_plus');
CREATE TYPE rule_kind          AS ENUM ('filter', 'guidance');
CREATE TYPE rule_status        AS ENUM ('proposed', 'active', 'disabled');
CREATE TYPE prompt_status      AS ENUM ('draft', 'active', 'retired');
-- Why a whole source run failed. 'blocked' = 403/429, the site refuses the scout.
CREATE TYPE run_error_type     AS ENUM ('http_error', 'blocked', 'timeout', 'network', 'bad_response', 'other');
-- Where a fetched posting is in being read: pending = not read yet, done = read, failed = could not be read.
CREATE TYPE extraction_status  AS ENUM ('pending', 'done', 'failed');


-- ---------------------------------------------------------------------
-- 2. Helper: keeps updated_at current on every UPDATE.
-- ---------------------------------------------------------------------
CREATE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;


-- ---------------------------------------------------------------------
-- 3. You: profile, experiences, skills
-- ---------------------------------------------------------------------

-- The root. One row per CV variant ("AI engineer", "data analyst").
CREATE TABLE profile (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name        text  NOT NULL,
  label       text  NOT NULL UNIQUE,
  contact     jsonb NOT NULL DEFAULT '{}',   -- email, phone, links
  preferences jsonb NOT NULL DEFAULT '{}',   -- locations, hours, deal-breakers
  summary     text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Your master CV split into units. Parent of work_experiences and projects.
CREATE TABLE experiences (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  profile_id  bigint NOT NULL REFERENCES profile(id) ON DELETE CASCADE,
  type        experience_type NOT NULL,
  title       text NOT NULL,
  org         text,                          -- employer or university, null for personal projects
  start_date  date,
  end_date    date,                          -- null = ongoing
  bullets     jsonb NOT NULL DEFAULT '[]',   -- original achievement lines, never rewritten
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (end_date IS NULL OR start_date IS NULL OR end_date >= start_date),
  -- These two exist only so other tables can point at (id, type) and (id, profile_id):
  UNIQUE (id, type),
  UNIQUE (id, profile_id)
);

-- Child of experiences, only for type 'work'.
-- The (experience_id, type) foreign key makes it impossible to attach
-- work details to an experience that is a project.
CREATE TABLE work_experiences (
  experience_id   bigint PRIMARY KEY,
  type            experience_type NOT NULL DEFAULT 'work' CHECK (type = 'work'),
  employment_type employment_type,
  work_mode       work_mode,
  location        text,
  FOREIGN KEY (experience_id, type) REFERENCES experiences(id, type) ON DELETE CASCADE
);

-- Child of experiences, only for type 'project'.
CREATE TABLE projects (
  experience_id bigint PRIMARY KEY,
  type          experience_type NOT NULL DEFAULT 'project' CHECK (type = 'project'),
  context       project_context,
  repo_url      text,
  demo_url      text,
  team_size     smallint CHECK (team_size >= 1),   -- 1 = solo
  FOREIGN KEY (experience_id, type) REFERENCES experiences(id, type) ON DELETE CASCADE
);

-- The dictionary: every skill exists once.
CREATE TABLE skills (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  parent_skill_id bigint REFERENCES skills(id) ON DELETE SET NULL,   -- numpy -> Python
  name            text NOT NULL,
  category        text,                                             -- language, library, tool, domain...
  aliases         text[] NOT NULL DEFAULT '{}',                     -- other spellings: {Postgres, PG}
  CHECK (parent_skill_id IS NULL OR parent_skill_id <> id)
);
-- "Python" and "python" count as the same skill.
CREATE UNIQUE INDEX skills_name_lower_uq ON skills (lower(name));
-- Fast "is this word an alias of some skill?" lookups.
CREATE INDEX skills_aliases_gin ON skills USING gin (aliases);

-- Which skills a profile claims, and how well.
CREATE TABLE my_skills (
  profile_id bigint NOT NULL REFERENCES profile(id) ON DELETE CASCADE,
  skill_id   bigint NOT NULL REFERENCES skills(id),
  level      skill_level NOT NULL DEFAULT 'intermediate',
  years      numeric(4,1) CHECK (years >= 0),
  PRIMARY KEY (profile_id, skill_id)
);

-- Proof: which experience shows which of YOUR skills.
-- (profile_id, skill_id) -> my_skills: no proof for a skill you don't claim.
-- (experience_id, profile_id) -> experiences: the experience must be the same profile's.
CREATE TABLE experience_skills (
  experience_id bigint NOT NULL,
  skill_id      bigint NOT NULL,
  profile_id    bigint NOT NULL,
  PRIMARY KEY (experience_id, skill_id),
  FOREIGN KEY (profile_id, skill_id)    REFERENCES my_skills(profile_id, skill_id) ON DELETE CASCADE,
  FOREIGN KEY (experience_id, profile_id) REFERENCES experiences(id, profile_id)   ON DELETE CASCADE
);
CREATE INDEX experience_skills_skill_idx ON experience_skills (profile_id, skill_id);


-- ---------------------------------------------------------------------
-- 4. The market: companies, scout runs, jobs
-- ---------------------------------------------------------------------

-- Employers and startups. Facts about the company only; your pursuit of it lives in leads.
CREATE TABLE companies (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name        text NOT NULL,
  website     text,
  careers_url text,
  -- Every other name the company is known by ("Keywords Intl1" on one board, "Keywords Studios"
  -- on another). No name or alias may belong to two companies: see companies_names_unique below.
  aliases     text[] NOT NULL DEFAULT '{}',
  about       text,                          -- fetched site text, used for cover letter hooks
  -- Filled by the LLM from the website and funding news; null = unknown.
  -- "Startup" is a fact that changes over time, so it's a column, not a separate table.
  company_type company_type,
  stage        company_stage,
  company_size company_size,
  founded_year smallint CHECK (founded_year BETWEEN 1000 AND 2100),
  funding     jsonb NOT NULL DEFAULT '[]',   -- rounds as reported: [{round, amount, date, source}]
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  -- Funding stages only make sense for startups and scaleups; any company can be public.
  -- A 200-year-old private company has no stage (null). A stage other than public needs the
  -- type to be set: an empty type must fail, and `NULL IN (...)` alone would let it through.
  CHECK (stage IS NULL OR stage = 'public'
         OR coalesce(company_type IN ('startup', 'scaleup'), false)),
  -- Only the clear contradictions are refused. Series A, series B and bootstrapped fit both
  -- types, so they stay allowed. An empty type or stage passes: unknown is not a contradiction.
  CHECK (NOT ((company_type = 'startup' AND stage = 'series_c_plus')
           OR (company_type = 'scaleup' AND stage IN ('pre_seed', 'seed'))))
);
CREATE UNIQUE INDEX companies_name_lower_uq ON companies (lower(name));
CREATE INDEX companies_type_idx ON companies (company_type);

-- A unique index cannot make the elements of an array unique, so a trigger does it: a company's
-- name and aliases, ignoring case and outer spaces, must not appear among the name or aliases of
-- any other company, nor twice in its own list. The advisory lock is taken per name, in sorted
-- order (so two transactions never wait on each other in a circle), and held until the
-- transaction ends: two transactions that add the same name run one after the other, and the
-- second sees the first's company when it checks.
CREATE FUNCTION companies_names_unique() RETURNS trigger AS $$
DECLARE
  names         text[];
  aliases_lower text[];
  one           text;
BEGIN
  -- No name is the NOT NULL rule's to refuse, with its own error.
  IF NEW.name IS NULL THEN
    RETURN NEW;
  END IF;

  IF EXISTS (SELECT 1 FROM unnest(NEW.aliases) AS a WHERE a IS NULL OR btrim(a) = '') THEN
    RAISE EXCEPTION 'an alias of company "%" is empty', NEW.name
      USING ERRCODE = 'check_violation';
  END IF;

  SELECT coalesce(array_agg(lower(btrim(a))), '{}') INTO aliases_lower FROM unnest(NEW.aliases) AS a;
  names := array_append(aliases_lower, lower(btrim(NEW.name)));

  IF cardinality(names) <> (SELECT count(DISTINCT x) FROM unnest(names) AS x) THEN
    RAISE EXCEPTION 'company "%" lists the same name twice (its name counts as one)', NEW.name
      USING ERRCODE = 'unique_violation';
  END IF;

  FOR one IN SELECT DISTINCT x FROM unnest(names) AS x ORDER BY x LOOP
    PERFORM pg_advisory_xact_lock(hashtext('company_name:' || one));
  END LOOP;

  -- A name equal to another company's name is not checked here: companies_name_lower_uq refuses
  -- it, and `INSERT ... ON CONFLICT DO NOTHING` relies on that being the only thing that refuses.
  IF EXISTS (
    SELECT 1 FROM companies c
    WHERE c.id IS DISTINCT FROM NEW.id
      AND (lower(btrim(c.name)) = ANY (aliases_lower)
           OR EXISTS (SELECT 1 FROM unnest(c.aliases) AS a WHERE lower(btrim(a)) = ANY (names)))
  ) THEN
    RAISE EXCEPTION 'a name of company "%" already belongs to another company', NEW.name
      USING ERRCODE = 'unique_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER companies_names_unique
  BEFORE INSERT OR UPDATE OF name, aliases ON companies
  FOR EACH ROW EXECUTE FUNCTION companies_names_unique();

-- The scout's to-do list: every place it checks, and how.
-- The worker reads the active rows each run. Each one still needs a parser module in code.
CREATE TABLE sources (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name        text NOT NULL UNIQUE,              -- e.g. arbeitnow; must match the parser module name
  kind        source_kind  NOT NULL,
  method      fetch_method NOT NULL,
  base_url    text NOT NULL,
  fetch_every interval NOT NULL DEFAULT '6 hours',
  active      boolean NOT NULL DEFAULT true,     -- switch off without deleting history
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per scout run per source. Lets you see when a source breaks.
CREATE TABLE source_runs (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id   bigint NOT NULL REFERENCES sources(id),
  started_at  timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  found       integer NOT NULL DEFAULT 0,
  new         integer NOT NULL DEFAULT 0,
  failed      integer NOT NULL DEFAULT 0,
  error       text,             -- the readable reason, e.g. "HTTP 503 from arbeitnow"
  error_type  run_error_type,   -- the category, for counting errors per source
  CHECK ((error IS NULL) = (error_type IS NULL)),
  UNIQUE (id, source_id)   -- target for jobs/leads, so their run and source can't disagree
);
CREATE INDEX source_runs_source_idx ON source_runs (source_id, started_at DESC);
-- One unfinished run per source. The row is the lock: a second worker that tries to
-- start the same source is rejected by the database, so there is no gap between
-- "check if running" and "start running" for two workers to slip into.
CREATE UNIQUE INDEX source_runs_one_open_uq ON source_runs (source_id) WHERE finished_at IS NULL;

-- One row per job. The same job seen on several boards, or on a board and on the company's own
-- page, is still one row: where it was shown is in job_listings, what we fetched is in job_fetches.
CREATE TABLE jobs (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  company_id       bigint NOT NULL REFERENCES companies(id),
  apply_url        text UNIQUE,                  -- the link you apply with: the first board's page at first, replaced by the company's own page once we find it; null only for pasted text without a link
  title            text NOT NULL,
  location         text,
  work_mode        work_mode,
  employment_type  employment_type,
  hours_min        smallint CHECK (hours_min BETWEEN 1 AND 80),
  hours_max        smallint CHECK (hours_max BETWEEN 1 AND 80),
  description      text,                         -- null only while status is needs_text
  description_hash text,                         -- hash of the cleaned description (lowercase, no HTML/punctuation)
  posted_at        timestamptz,
  status           job_status NOT NULL DEFAULT 'new',
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CHECK (hours_min IS NULL OR hours_max IS NULL OR hours_min <= hours_max),
  -- A job has its text, except one we only know by title and company so far.
  CHECK (description IS NOT NULL OR status = 'needs_text'),
  -- The hash always goes with the text it was made from: the duplicate check depends on it.
  CHECK ((description IS NULL) = (description_hash IS NULL))
);
CREATE INDEX jobs_status_idx  ON jobs (status);
CREATE INDEX jobs_company_idx ON jobs (company_id);
CREATE INDEX jobs_posted_idx  ON jobs (posted_at DESC);
-- The same text, at the same company and place, is the same job. The database refuses the second
-- row, so two workers can never both insert it. A missing place counts as an empty one, and
-- "Berlin" and "Berlin, Germany" count as different places: when unsure, keep two jobs.
-- Jobs without a text yet (null hash) are never compared.
CREATE UNIQUE INDEX jobs_same_text_uq
  ON jobs (company_id, description_hash, lower(btrim(coalesce(location, ''))));
-- For the near-copy check (text similarity), which comes after the main pipeline is done.
CREATE INDEX jobs_description_trgm ON jobs USING gin (description gin_trgm_ops);

-- Staging: one row per individual posting we fetched, saved exactly as it arrived, before it is
-- read. The job it becomes is filled in later, so job_id is empty until then (and stays empty if
-- the posting can't be read). Seeing the same posting again updates this row, not a new one.
CREATE TABLE job_fetches (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_run_id       bigint REFERENCES source_runs(id),   -- the latest run that fetched it; null if pasted by hand
  job_id              bigint REFERENCES jobs(id),   -- no cascade: a job that has fetches is never deleted
  url                 text UNIQUE,                  -- the posting's link on its source; null only for pasted text without a link
  raw                 jsonb NOT NULL,               -- original payload or {"html": "..."}
  fetched_at          timestamptz NOT NULL DEFAULT now(),
  extraction_status   extraction_status NOT NULL DEFAULT 'pending',
  extraction_attempts smallint NOT NULL DEFAULT 0,
  last_error          text,
  -- A posting that was read must have become a job.
  CHECK (extraction_status <> 'done' OR job_id IS NOT NULL)
);
CREATE INDEX job_fetches_run_idx ON job_fetches (source_run_id);
CREATE INDEX job_fetches_job_idx ON job_fetches (job_id);
-- The retry queue: postings still waiting to be read, or that failed.
CREATE INDEX job_fetches_unread_idx ON job_fetches (fetched_at) WHERE extraction_status <> 'done';

-- Where each source showed a job, and when we saw it. One job can have a
-- listing on many sources; the same link is stored once per source.
CREATE TABLE job_listings (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id   bigint NOT NULL REFERENCES sources(id),
  job_id      bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  listing_url text NOT NULL,
  first_seen  timestamptz NOT NULL DEFAULT now(),
  last_seen   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_id, listing_url),
  CHECK (last_seen >= first_seen)
);
CREATE INDEX job_listings_job_idx ON job_listings (job_id);

-- What each job asks for. skill_id must exist in skills first.
CREATE TABLE job_skills (
  job_id     bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  skill_id   bigint NOT NULL REFERENCES skills(id),
  importance importance NOT NULL DEFAULT 'required',
  PRIMARY KEY (job_id, skill_id)
);
CREATE INDEX job_skills_skill_idx ON job_skills (skill_id);


-- A lead: an event that makes a company worth approaching before it posts a job,
-- e.g. "raised a Series A". One company can be a lead several times (one per event).
CREATE TABLE leads (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  company_id     bigint NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  source_id      bigint NOT NULL REFERENCES sources(id),   -- e.g. brutkasten
  source_run_id  bigint,
  source_url     text NOT NULL,                 -- the article
  discovered_at  timestamptz NOT NULL DEFAULT now(),
  trigger_reason text NOT NULL,                 -- "Series A, EUR 5M, building LLM agents"
  status         lead_status NOT NULL DEFAULT 'new',
  history        jsonb NOT NULL DEFAULT '[]',   -- outreach timeline: [{at, channel, contact, note}]
  job_id         bigint REFERENCES jobs(id) ON DELETE SET NULL,   -- the posting it turned into
  -- One article can mention several companies, but each company once per article:
  UNIQUE (company_id, source_url),
  -- A converted lead must point to the job it became:
  CHECK (status <> 'converted' OR job_id IS NOT NULL),
  FOREIGN KEY (source_run_id, source_id) REFERENCES source_runs(id, source_id)
);
CREATE INDEX leads_status_idx  ON leads (status);
CREATE INDEX leads_company_idx ON leads (company_id);


-- ---------------------------------------------------------------------
-- 5. Judgement and learning: rules, prompts, the LLM's opinion and yours
-- ---------------------------------------------------------------------

-- What the learner (an LLM step) has learned from your decisions.
-- It proposes, code validates, you approve. Only active rules reach the classifier.
CREATE TABLE learned_rules (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  applies_to   target_type NOT NULL,     -- which classifier uses it
  rule         text NOT NULL,            -- plain words: "Reject jobs that require German"
  kind         rule_kind NOT NULL,       -- filter = code rejects before the LLM; guidance = goes in the prompt
  status       rule_status NOT NULL DEFAULT 'proposed',
  created_at   timestamptz NOT NULL DEFAULT now(),
  activated_at timestamptz,              -- when you approved it
  CHECK (status = 'proposed' OR activated_at IS NOT NULL),
  UNIQUE (id, applies_to)                -- target for prompt_rules
);
CREATE INDEX learned_rules_active_idx ON learned_rules (applies_to) WHERE status = 'active';

-- Every version of the classifier prompt, saved in full.
-- A new version starts as draft, must pass the regression test on past decisions, then goes active.
CREATE TABLE prompts (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  target       target_type NOT NULL,     -- job or lead classifier
  version      text NOT NULL UNIQUE,     -- e.g. job-v3
  template     text NOT NULL,            -- the full prompt text
  status       prompt_status NOT NULL DEFAULT 'draft',
  created_at   timestamptz NOT NULL DEFAULT now(),
  activated_at timestamptz,
  CHECK (status = 'draft' OR activated_at IS NOT NULL),
  UNIQUE (id, target)                    -- target for prompt_rules
);
-- Only one live prompt per classifier:
CREATE UNIQUE INDEX prompts_one_active_uq ON prompts (target) WHERE status = 'active';

-- Snapshot: exactly which rules were part of each prompt version.
-- The target column makes sure a job prompt can only include job rules.
CREATE TABLE prompt_rules (
  prompt_id bigint NOT NULL,
  rule_id   bigint NOT NULL,
  target    target_type NOT NULL,
  PRIMARY KEY (prompt_id, rule_id),
  FOREIGN KEY (prompt_id, target) REFERENCES prompts(id, target) ON DELETE CASCADE,
  FOREIGN KEY (rule_id, target)   REFERENCES learned_rules(id, applies_to)
);
CREATE INDEX prompt_rules_rule_idx ON prompt_rules (rule_id);

-- The LLM's verdict on a job OR a lead. Many per item: one per profile per prompt run.
CREATE TABLE classifications (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id              bigint REFERENCES jobs(id)  ON DELETE CASCADE,
  lead_id             bigint REFERENCES leads(id) ON DELETE CASCADE,
  profile_id          bigint NOT NULL REFERENCES profile(id) ON DELETE CASCADE,
  prompt_id           bigint NOT NULL REFERENCES prompts(id),       -- exact prompt + rules that produced this
  is_match            boolean  NOT NULL,
  score               smallint NOT NULL CHECK (score BETWEEN 0 AND 100),
  result              jsonb    NOT NULL DEFAULT '{}',   -- job: {matched, easy_gaps, missing, red_flags, reason}
                                                      -- lead: {domain_match, stage, red_flags, angle, reason}
  rejected_by_rule_id bigint REFERENCES learned_rules(id),         -- set when a filter rejected it before the LLM
  model               text,                                        -- null when a filter decided
  created_at          timestamptz NOT NULL DEFAULT now(),
  -- Exactly one of job_id / lead_id is set:
  CHECK (num_nonnulls(job_id, lead_id) = 1),
  -- A filter rejection is always a non-match with score 0:
  CHECK (rejected_by_rule_id IS NULL OR (NOT is_match AND score = 0))
);
CREATE INDEX classifications_job_idx    ON classifications (job_id,  profile_id, created_at DESC);
CREATE INDEX classifications_lead_idx   ON classifications (lead_id, profile_id, created_at DESC);
CREATE INDEX classifications_prompt_idx ON classifications (prompt_id);
CREATE INDEX classifications_rule_idx   ON classifications (rejected_by_rule_id) WHERE rejected_by_rule_id IS NOT NULL;

-- Your verdict on a job OR a lead. At most one per item.
-- A decision on something the classifier rejected is an audit: it measures missed jobs.
CREATE TABLE decisions (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id     bigint UNIQUE REFERENCES jobs(id)  ON DELETE CASCADE,
  lead_id    bigint UNIQUE REFERENCES leads(id) ON DELETE CASCADE,
  decision   decision NOT NULL,
  reason     text,                           -- why; required for a no
  decided_at timestamptz NOT NULL DEFAULT now(),
  -- Exactly one of job_id / lead_id is set:
  CHECK (num_nonnulls(job_id, lead_id) = 1),
  CHECK (decision = 'yes' OR reason IS NOT NULL)
);

-- Why a rule exists: the decisions it was learned from.
CREATE TABLE rule_evidence (
  rule_id     bigint NOT NULL REFERENCES learned_rules(id) ON DELETE CASCADE,
  decision_id bigint NOT NULL REFERENCES decisions(id)     ON DELETE CASCADE,
  PRIMARY KEY (rule_id, decision_id)
);
CREATE INDEX rule_evidence_decision_idx ON rule_evidence (decision_id);

-- How well each prompt agrees with you. Computed live, never stale.
-- Uses the latest classification per item per prompt.
CREATE VIEW prompt_performance AS
WITH latest AS (
  SELECT DISTINCT ON (prompt_id, job_id, lead_id) prompt_id, job_id, lead_id, is_match
  FROM classifications
  ORDER BY prompt_id, job_id, lead_id, created_at DESC
), judged AS (
  SELECT l.prompt_id, l.is_match, d.decision
  FROM latest l
  JOIN decisions d ON d.job_id = l.job_id OR d.lead_id = l.lead_id
)
SELECT p.id AS prompt_id, p.target, p.version, p.status,
       count(j.decision)                                                   AS decided,
       round(100.0 * count(*) FILTER (WHERE j.is_match = (j.decision = 'yes'))
             / nullif(count(j.decision), 0), 1)                            AS agreement_pct,
       count(*) FILTER (WHERE j.is_match AND j.decision = 'no')            AS false_positives,  -- wasted your time
       count(*) FILTER (WHERE NOT j.is_match AND j.decision = 'yes')       AS false_negatives,  -- missed jobs
       count(*) FILTER (WHERE NOT j.is_match)                              AS audited
FROM prompts p
LEFT JOIN judged j ON j.prompt_id = p.id
GROUP BY p.id;

-- What each filter rule rejected, and how many of those you'd have wanted.
CREATE VIEW rule_impact AS
SELECT r.id AS rule_id, r.applies_to, r.rule, r.kind, r.status,
       count(c.id)                                     AS rejected,
       count(d.id) FILTER (WHERE d.decision = 'yes')   AS rejected_but_liked   -- > 0 means the rule is wrong
FROM learned_rules r
LEFT JOIN classifications c ON c.rejected_by_rule_id = r.id
LEFT JOIN decisions d ON d.job_id = c.job_id OR d.lead_id = c.lead_id
GROUP BY r.id;

-- State of every source, and whether it is time to fetch it again. Read by the scheduler.
-- A run succeeded if it finished without an error, and failed if it has an error.
-- Paste sources are never due: pasted jobs are processed when you paste them.
CREATE VIEW source_health AS
SELECT s.id AS source_id, s.name, s.method, s.active,
       r.last_run_at,
       r.last_success_at,
       r.consecutive_failures,
       s.active AND s.method <> 'paste'
         AND (r.last_run_at IS NULL OR now() - r.last_run_at >= s.fetch_every) AS is_due
FROM sources s
CROSS JOIN LATERAL (
  SELECT x.last_run_at,
         x.last_success_at,
         (SELECT count(*) FROM source_runs f
           WHERE f.source_id = s.id
             AND f.error IS NOT NULL
             AND f.started_at > coalesce(x.last_success_at, '-infinity')) AS consecutive_failures
  FROM (SELECT max(started_at) AS last_run_at,
               max(started_at) FILTER (WHERE error IS NULL AND finished_at IS NOT NULL)
                 AS last_success_at
        FROM source_runs WHERE source_id = s.id) x
) r;


-- ---------------------------------------------------------------------
-- 6. Output: tailored CVs and applications
-- ---------------------------------------------------------------------

-- One tailored CV + cover letter per job, versioned.
CREATE TABLE resumes (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id       bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  profile_id   bigint NOT NULL REFERENCES profile(id) ON DELETE CASCADE,
  version      integer NOT NULL DEFAULT 1,
  content      jsonb NOT NULL DEFAULT '{}',   -- free text only: {headline, summary}
  cover_letter text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (job_id, profile_id, version),
  UNIQUE (id, profile_id),   -- target for resume_skills / resume_experiences
  UNIQUE (id, job_id)        -- target for applications
);

-- Which of your skills a CV shows, in order.
-- (profile_id, skill_id) -> my_skills: a CV can't list a skill you don't claim.
CREATE TABLE resume_skills (
  resume_id  bigint NOT NULL,
  skill_id   bigint NOT NULL,
  profile_id bigint NOT NULL,
  position   smallint NOT NULL,
  PRIMARY KEY (resume_id, skill_id),
  FOREIGN KEY (resume_id, profile_id) REFERENCES resumes(id, profile_id) ON DELETE CASCADE,
  FOREIGN KEY (profile_id, skill_id)  REFERENCES my_skills(profile_id, skill_id)
);

-- Which experiences a CV shows, in order, with bullets reworded for that job.
CREATE TABLE resume_experiences (
  resume_id     bigint NOT NULL,
  experience_id bigint NOT NULL,
  profile_id    bigint NOT NULL,
  position      smallint NOT NULL,
  bullets       jsonb NOT NULL DEFAULT '[]',
  PRIMARY KEY (resume_id, experience_id),
  FOREIGN KEY (resume_id, profile_id)     REFERENCES resumes(id, profile_id) ON DELETE CASCADE,
  FOREIGN KEY (experience_id, profile_id) REFERENCES experiences(id, profile_id)
);

-- What you actually sent. One application per job.
-- (resume_id, job_id) -> resumes: the CV sent must be one made for this job.
CREATE TABLE applications (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id     bigint NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
  resume_id  bigint NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now(),
  status     application_status NOT NULL DEFAULT 'applied',
  history    jsonb NOT NULL DEFAULT '[]',   -- [{status, at, note}]
  FOREIGN KEY (resume_id, job_id) REFERENCES resumes(id, job_id)
);


-- ---------------------------------------------------------------------
-- 7. updated_at triggers
-- ---------------------------------------------------------------------
CREATE TRIGGER profile_updated_at     BEFORE UPDATE ON profile     FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER experiences_updated_at BEFORE UPDATE ON experiences FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER companies_updated_at   BEFORE UPDATE ON companies   FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER jobs_updated_at        BEFORE UPDATE ON jobs        FOR EACH ROW EXECUTE FUNCTION set_updated_at();
