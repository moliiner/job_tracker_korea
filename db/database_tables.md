# Database `neondb` (PostgreSQL on Neon) — tables and views

Generated on 2026-12-01 from `information_schema` (schema `public`). Source schema: `db/migrations/001_init.sql`. Row counts are a snapshot of that date.

## Summary

| Object | Type | Rows | Description |
|---|---|---:|---|
| `companies` | Table | 28 | Companies posting offers (one row per company, deduplicated by normalized name). |
| `job_offers` | Table | 90 | One row per unique offer (offer_id = hash of company + title), with the Claude evaluation, the match score and the first/last dates it was seen. |
| `offer_sightings` | Table | 1,462 | Every day an offer appeared in a source. Basis for monthly demand and offer lifetime. |
| `offer_skills` | Table | 101 | N:M relation between offers and skills (which skills each offer asks for). |
| `schema_migrations` | Table | 1 | Internal bookkeeping: SQL migrations already applied. |
| `skills` | Table | 84 | Skill catalog with unified names; in_my_cv flags skills present in the CV. |
| `v_language_visa` | View | 3 | % of offers open to English, with low Korean requirements and likely visa sponsorship, by month and role. |
| `v_monthly_demand` | View | 16 | New and active offers per month and role category. |
| `v_offers` | View | 90 | Flat offer view: company, latest link and source, days active and skills array. |
| `v_skill_ranking` | View | 84 | Most requested skills (only offers with evaluation_version >= 2). |
| `v_top_companies` | View | 28 | Companies with the most offers, with average match and visa likelihood. |

## `companies` (table)

Companies posting offers (one row per company, deduplicated by normalized name).

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `company_id` | integer | no | PK | `nextval('companies_company_id_seq'::regclass)` |
| `name` | text | no |  |  |
| `name_normalized` | text | no | UNIQUE |  |
| `created_at` | timestamp with time zone | no |  | `now()` |

## `job_offers` (table)

One row per unique offer (offer_id = hash of company + title), with the Claude evaluation, the match score and the first/last dates it was seen.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `offer_id` | text | no | PK |  |
| `company_id` | integer | no | FK → companies |  |
| `title` | text | no |  |  |
| `location` | text | yes |  |  |
| `description` | text | yes |  |  |
| `date_posted` | text | yes |  |  |
| `first_seen` | date | no |  |  |
| `last_seen` | date | no |  |  |
| `evaluated_at` | timestamp with time zone | yes |  |  |
| `evaluation_version` | smallint | yes |  |  |
| `role_category` | text | yes |  |  |
| `seniority` | text | yes |  |  |
| `english_ok` | boolean | yes |  |  |
| `korean_level_required` | text | yes |  |  |
| `languages_required` | text[] | yes |  |  |
| `visa_sponsorship_likelihood` | smallint | yes |  |  |
| `foreigner_friendly_signal` | boolean | yes |  |  |
| `salary_meets_minimum` | text | yes |  |  |
| `education_match` | text | yes |  |  |
| `cv_skills_matched` | text[] | yes |  |  |
| `match_score` | smallint | yes |  |  |
| `reasoning` | text | yes |  |  |
| `notified_at` | timestamp with time zone | yes |  |  |
| `created_at` | timestamp with time zone | no |  | `now()` |
| `updated_at` | timestamp with time zone | no |  | `now()` |

## `offer_sightings` (table)

Every day an offer appeared in a source. Basis for monthly demand and offer lifetime.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `offer_id` | text | no | PK, FK → job_offers |  |
| `seen_on` | date | no | PK |  |
| `source` | text | no | PK |  |
| `link` | text | yes |  |  |

## `offer_skills` (table)

N:M relation between offers and skills (which skills each offer asks for).

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `offer_id` | text | no | PK, FK → job_offers |  |
| `skill_id` | integer | no | PK, FK → skills |  |

## `schema_migrations` (table)

Internal bookkeeping: SQL migrations already applied.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `version` | text | no | PK |  |
| `applied_at` | timestamp with time zone | no |  | `now()` |

## `skills` (table)

Skill catalog with unified names; in_my_cv flags skills present in the CV.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `skill_id` | integer | no | PK | `nextval('skills_skill_id_seq'::regclass)` |
| `name` | text | no |  |  |
| `name_normalized` | text | no | UNIQUE |  |
| `in_my_cv` | boolean | no |  | `false` |

## `v_language_visa` (view)

% of offers open to English, with low Korean requirements and likely visa sponsorship, by month and role.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `month` | date | yes |  |  |
| `role_category` | text | yes |  |  |
| `offers` | bigint | yes |  |  |
| `pct_english_ok` | numeric | yes |  |  |
| `pct_low_korean` | numeric | yes |  |  |
| `pct_visa_likely` | numeric | yes |  |  |
| `avg_visa_likelihood` | numeric | yes |  |  |

## `v_monthly_demand` (view)

New and active offers per month and role category.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `month` | date | yes |  |  |
| `role_category` | text | yes |  |  |
| `new_offers` | bigint | yes |  |  |
| `active_offers` | bigint | yes |  |  |

## `v_offers` (view)

Flat offer view: company, latest link and source, days active and skills array.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `offer_id` | text | yes |  |  |
| `company` | text | yes |  |  |
| `title` | text | yes |  |  |
| `location` | text | yes |  |  |
| `role_category` | text | yes |  |  |
| `seniority` | text | yes |  |  |
| `english_ok` | boolean | yes |  |  |
| `korean_level_required` | text | yes |  |  |
| `visa_sponsorship_likelihood` | smallint | yes |  |  |
| `foreigner_friendly_signal` | boolean | yes |  |  |
| `match_score` | smallint | yes |  |  |
| `reasoning` | text | yes |  |  |
| `first_seen` | date | yes |  |  |
| `last_seen` | date | yes |  |  |
| `days_active` | integer | yes |  |  |
| `evaluated_at` | timestamp with time zone | yes |  |  |
| `evaluation_version` | smallint | yes |  |  |
| `notified_at` | timestamp with time zone | yes |  |  |
| `source` | text | yes |  |  |
| `link` | text | yes |  |  |
| `skills` | text[] | yes |  |  |

## `v_skill_ranking` (view)

Most requested skills (only offers with evaluation_version >= 2).

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `skill` | text | yes |  |  |
| `in_my_cv` | boolean | yes |  |  |
| `offers` | bigint | yes |  |  |
| `pct_of_offers` | numeric | yes |  |  |

## `v_top_companies` (view)

Companies with the most offers, with average match and visa likelihood.

| Column | Type | Nullable | Keys | Default |
|---|---|---|---|---|
| `company` | text | yes |  |  |
| `offers` | bigint | yes |  |  |
| `evaluated_offers` | bigint | yes |  |  |
| `avg_match_score` | numeric | yes |  |  |
| `avg_visa_likelihood` | numeric | yes |  |  |
| `first_seen` | date | yes |  |  |
| `last_seen` | date | yes |  |  |
