-- =====================================================================
-- 001_init.sql — Core schema for the Korea tech job market tracker
-- Target: PostgreSQL 16+ (Neon)
-- =====================================================================

-- ---------------------------------------------------------------------
-- companies: one row per hiring company (deduplicated by normalized name)
-- ---------------------------------------------------------------------
CREATE TABLE companies (
    company_id       SERIAL PRIMARY KEY,
    name             TEXT        NOT NULL,
    name_normalized  TEXT        NOT NULL UNIQUE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------
-- job_offers: one row per unique offer (offer_id = hash of company + title)
-- Every collected offer is stored (for market analysis); only offers that
-- pass the quick filter are evaluated by the LLM (evaluated_at IS NOT NULL).
-- ---------------------------------------------------------------------
CREATE TABLE job_offers (
    offer_id                     TEXT        PRIMARY KEY,
    company_id                   INTEGER     NOT NULL REFERENCES companies (company_id),
    title                        TEXT        NOT NULL,
    location                     TEXT,
    description                  TEXT,
    date_posted                  TEXT,          -- as reported by the source (format varies)

    first_seen                   DATE        NOT NULL,
    last_seen                    DATE        NOT NULL,

    -- LLM evaluation (NULL until evaluated)
    evaluated_at                 TIMESTAMPTZ,
    evaluation_version           SMALLINT,      -- 1 = legacy import (no skills), 2 = full extraction
    role_category                TEXT,
    seniority                    TEXT CHECK (seniority IN ('intern', 'junior', 'mid', 'senior', 'lead', 'unknown')),
    english_ok                   BOOLEAN,       -- NULL = unknown
    korean_level_required        TEXT CHECK (korean_level_required IN ('none', 'basic', 'conversational', 'business', 'native', 'unknown')),
    languages_required           TEXT[],
    visa_sponsorship_likelihood  SMALLINT CHECK (visa_sponsorship_likelihood BETWEEN 0 AND 100),
    foreigner_friendly_signal    BOOLEAN,
    salary_meets_minimum         TEXT,
    education_match              TEXT,
    cv_skills_matched            TEXT[],        -- skills of the offer that are also in the candidate's CV
    match_score                  SMALLINT CHECK (match_score BETWEEN 0 AND 100),
    reasoning                    TEXT,

    -- Telegram notification (NULL = not sent yet)
    notified_at                  TIMESTAMPTZ,

    created_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),

    CHECK (last_seen >= first_seen)
);

CREATE INDEX idx_job_offers_company    ON job_offers (company_id);
CREATE INDEX idx_job_offers_first_seen ON job_offers (first_seen);
CREATE INDEX idx_job_offers_role       ON job_offers (role_category);
CREATE INDEX idx_job_offers_pending    ON job_offers (first_seen) WHERE notified_at IS NULL AND evaluated_at IS NOT NULL;

-- ---------------------------------------------------------------------
-- offer_sightings: every day an offer is returned by a source.
-- Drives demand-over-time analysis and offer lifetime.
-- ---------------------------------------------------------------------
CREATE TABLE offer_sightings (
    offer_id  TEXT NOT NULL REFERENCES job_offers (offer_id) ON DELETE CASCADE,
    seen_on   DATE NOT NULL,
    source    TEXT NOT NULL,
    link      TEXT,
    PRIMARY KEY (offer_id, seen_on, source)
);

CREATE INDEX idx_offer_sightings_seen_on ON offer_sightings (seen_on);

-- ---------------------------------------------------------------------
-- skills: canonical skill catalog; offer_skills: N:M offer <-> skill
-- ---------------------------------------------------------------------
CREATE TABLE skills (
    skill_id         SERIAL  PRIMARY KEY,
    name             TEXT    NOT NULL,
    name_normalized  TEXT    NOT NULL UNIQUE,
    in_my_cv         BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE offer_skills (
    offer_id  TEXT    NOT NULL REFERENCES job_offers (offer_id) ON DELETE CASCADE,
    skill_id  INTEGER NOT NULL REFERENCES skills (skill_id),
    PRIMARY KEY (offer_id, skill_id)
);

CREATE INDEX idx_offer_skills_skill ON offer_skills (skill_id);

-- =====================================================================
-- Analysis views (used by the dashboard and for BI tools)
-- =====================================================================

-- Flat offer view: one row per offer with company, latest link/source and skills
CREATE VIEW v_offers AS
SELECT
    o.offer_id,
    c.name                                AS company,
    o.title,
    o.location,
    o.role_category,
    o.seniority,
    o.english_ok,
    o.korean_level_required,
    o.visa_sponsorship_likelihood,
    o.foreigner_friendly_signal,
    o.match_score,
    o.reasoning,
    o.first_seen,
    o.last_seen,
    (o.last_seen - o.first_seen) + 1      AS days_active,
    o.evaluated_at,
    o.evaluation_version,
    o.notified_at,
    ls.source,
    ls.link,
    COALESCE(sk.skills, ARRAY[]::TEXT[])  AS skills
FROM job_offers o
JOIN companies c ON c.company_id = o.company_id
LEFT JOIN LATERAL (
    SELECT s.source, s.link
    FROM offer_sightings s
    WHERE s.offer_id = o.offer_id
    ORDER BY s.seen_on DESC
    LIMIT 1
) ls ON TRUE
LEFT JOIN LATERAL (
    SELECT array_agg(k.name ORDER BY k.name) AS skills
    FROM offer_skills os
    JOIN skills k ON k.skill_id = os.skill_id
    WHERE os.offer_id = o.offer_id
) sk ON TRUE;

-- Skill ranking: how many offers ask for each skill (only fully extracted offers)
CREATE VIEW v_skill_ranking AS
WITH base AS (
    SELECT count(*) AS total_offers
    FROM job_offers
    WHERE evaluation_version >= 2
)
SELECT
    k.name                                                     AS skill,
    k.in_my_cv,
    count(*)                                                   AS offers,
    round(100.0 * count(*) / NULLIF(base.total_offers, 0), 1)  AS pct_of_offers
FROM offer_skills os
JOIN skills k     ON k.skill_id = os.skill_id
JOIN job_offers o ON o.offer_id = os.offer_id AND o.evaluation_version >= 2
CROSS JOIN base
GROUP BY k.name, k.in_my_cv, base.total_offers
ORDER BY offers DESC, skill;

-- Monthly demand: new offers per month and offers active (seen) per month, by role
CREATE VIEW v_monthly_demand AS
WITH new_offers AS (
    SELECT date_trunc('month', first_seen)::DATE AS month,
           COALESCE(role_category, 'not_evaluated') AS role_category,
           count(*) AS new_offers
    FROM job_offers
    GROUP BY 1, 2
),
active_offers AS (
    SELECT date_trunc('month', s.seen_on)::DATE AS month,
           COALESCE(o.role_category, 'not_evaluated') AS role_category,
           count(DISTINCT s.offer_id) AS active_offers
    FROM offer_sightings s
    JOIN job_offers o ON o.offer_id = s.offer_id
    GROUP BY 1, 2
)
SELECT
    COALESCE(n.month, a.month)                  AS month,
    COALESCE(n.role_category, a.role_category)  AS role_category,
    COALESCE(n.new_offers, 0)                   AS new_offers,
    COALESCE(a.active_offers, 0)                AS active_offers
FROM new_offers n
FULL OUTER JOIN active_offers a
    ON a.month = n.month AND a.role_category = n.role_category
ORDER BY month, role_category;

-- Top hiring companies
CREATE VIEW v_top_companies AS
SELECT
    c.name                                       AS company,
    count(*)                                     AS offers,
    count(*) FILTER (WHERE o.evaluated_at IS NOT NULL) AS evaluated_offers,
    round(avg(o.match_score), 1)                 AS avg_match_score,
    round(avg(o.visa_sponsorship_likelihood), 1) AS avg_visa_likelihood,
    min(o.first_seen)                            AS first_seen,
    max(o.last_seen)                             AS last_seen
FROM job_offers o
JOIN companies c ON c.company_id = o.company_id
GROUP BY c.name
ORDER BY offers DESC, company;

-- Language and visa openness, by month and role (only fully extracted offers)
CREATE VIEW v_language_visa AS
SELECT
    date_trunc('month', first_seen)::DATE                                         AS month,
    role_category,
    count(*)                                                                      AS offers,
    round(100.0 * count(*) FILTER (WHERE english_ok) / count(*), 1)               AS pct_english_ok,
    round(100.0 * count(*) FILTER (WHERE korean_level_required IN ('none', 'basic', 'conversational')) / count(*), 1)
                                                                                  AS pct_low_korean,
    round(100.0 * count(*) FILTER (WHERE visa_sponsorship_likelihood >= 50) / count(*), 1)
                                                                                  AS pct_visa_likely,
    round(avg(visa_sponsorship_likelihood), 1)                                    AS avg_visa_likelihood
FROM job_offers
WHERE evaluation_version >= 2
GROUP BY 1, 2
ORDER BY 1, 2;
