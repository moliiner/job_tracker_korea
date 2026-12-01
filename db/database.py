"""
PostgreSQL (Neon) access layer for the job tracker.

- Migrations: db/migrations/NNN_*.sql files, applied in order and recorded
  in the schema_migrations table (each one in its own transaction).
- The database is the source of truth: which offers have been seen, evaluated and notified.
"""
import logging
import os
import re
import unicodedata
from pathlib import Path

import pandas as pd
import psycopg
from dotenv import load_dotenv

from skills import canonical_skill, is_cv_skill

load_dotenv()

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


# ---------------------------------------------------------------------------
# Connection and migrations
# ---------------------------------------------------------------------------

def get_connection():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set (see .env or the GitHub secrets).")
    # autocommit: each standalone statement commits on its own and each `with conn.transaction()`
    # is a real transaction (without autocommit they would be savepoints of an implicit
    # transaction that would not commit until the connection is closed).
    return psycopg.connect(url, connect_timeout=30, autocommit=True)


def run_migrations(conn):
    """Applies pending .sql migrations in order. Returns the ones applied."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     TEXT PRIMARY KEY,
            applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)

    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    newly_applied = []

    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version = path.stem
        if version in applied:
            continue
        logger.info("DB: applying migration %s", version)
        with conn.transaction():
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
        newly_applied.append(version)

    return newly_applied


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def normalize_name(value):
    """Lowercase, Unicode NFKC, without spaces/symbols (keeps Korean letters)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = unicodedata.normalize("NFKC", str(value)).lower()
    return re.sub(r"[\W_]+", "", text)


def _clean(value):
    """Converts NaN/'N/A'/'' (and the legacy 'N/D') to None so they are stored as NULL."""
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if isinstance(value, str) and value.strip() in ("", "N/A", "N/D", "nan"):
        return None
    return value


def _to_bool(value):
    """LLM true/false/'unknown' -> True/False/None."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v == "true":
            return True
        if v == "false":
            return False
    return None


def _to_text_list(value):
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


def _to_percent(value):
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError):
        return None


def _choice(value, allowed):
    v = str(value).strip().lower() if value is not None else ""
    return v if v in allowed else "unknown"


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------

def upsert_company(conn, name):
    name = _clean(name) or "Unknown"
    normalized = normalize_name(name) or "unknown"
    row = conn.execute(
        """
        INSERT INTO companies (name, name_normalized) VALUES (%s, %s)
        ON CONFLICT (name_normalized) DO UPDATE SET name_normalized = EXCLUDED.name_normalized
        RETURNING company_id
        """,
        (name, normalized),
    ).fetchone()
    return row[0]


def record_collected_offers(conn, df, seen_on):
    """
    Records every offer collected today: creates new ones (first_seen = today),
    updates last_seen of known ones and stores today's sighting.
    `df` must have offer_id, company, title, location, description, date_posted, source, link.
    """
    with conn.transaction():
        for row in df.to_dict(orient="records"):
            company_id = upsert_company(conn, row.get("company"))
            conn.execute(
                """
                INSERT INTO job_offers (offer_id, company_id, title, location, description,
                                        date_posted, first_seen, last_seen)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (offer_id) DO UPDATE
                    SET last_seen  = GREATEST(job_offers.last_seen, EXCLUDED.last_seen),
                        updated_at = now()
                """,
                (
                    row["offer_id"], company_id, _clean(row.get("title")) or "Unknown",
                    _clean(row.get("location")), _clean(row.get("description")),
                    _clean(row.get("date_posted")), seen_on, seen_on,
                ),
            )
            conn.execute(
                """
                INSERT INTO offer_sightings (offer_id, seen_on, source, link)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (offer_id, seen_on, source) DO NOTHING
                """,
                (row["offer_id"], seen_on, _clean(row.get("source")) or "unknown", _clean(row.get("link"))),
            )


def get_unevaluated_ids(conn, offer_ids):
    """From the given list, returns the offers not yet evaluated by the LLM."""
    offer_ids = list(offer_ids)
    if not offer_ids:
        return set()
    rows = conn.execute(
        "SELECT offer_id FROM job_offers WHERE offer_id = ANY(%s) AND evaluated_at IS NULL",
        (offer_ids,),
    ).fetchall()
    return {r[0] for r in rows}


def save_evaluation(conn, offer_id, result, match_score):
    """Saves an offer's LLM result and score, with its skills (in one transaction)."""
    with conn.transaction():
        conn.execute(
            """
            UPDATE job_offers SET
                evaluated_at                = now(),
                evaluation_version          = 2,
                role_category               = %s,
                seniority                   = %s,
                english_ok                  = %s,
                korean_level_required       = %s,
                languages_required          = %s,
                visa_sponsorship_likelihood = %s,
                foreigner_friendly_signal   = %s,
                salary_meets_minimum        = %s,
                education_match             = %s,
                cv_skills_matched           = %s,
                match_score                 = %s,
                reasoning                   = %s,
                updated_at                  = now()
            WHERE offer_id = %s
            """,
            (
                _clean(result.get("role_category")) or "other",
                _choice(result.get("seniority"), {"intern", "junior", "mid", "senior", "lead"}),
                _to_bool(result.get("english_ok")),
                _choice(result.get("korean_level_required"),
                        {"none", "basic", "conversational", "business", "native"}),
                _to_text_list(result.get("languages_required")),
                _to_percent(result.get("visa_sponsorship_likelihood")),
                _to_bool(result.get("foreigner_friendly_signal")),
                str(result.get("salary_meets_minimum", "unknown")),
                str(result.get("education_match", "unknown")),
                _to_text_list(result.get("technologies_found")),
                _to_percent(match_score),
                _clean(result.get("reasoning")),
                offer_id,
            ),
        )
        save_offer_skills(conn, offer_id, result.get("skills_required"))


def save_offer_skills(conn, offer_id, raw_skills):
    seen = set()
    for raw in _to_text_list(raw_skills):
        parsed = canonical_skill(raw)
        if not parsed or parsed[1] in seen:
            continue
        name, normalized = parsed
        seen.add(normalized)
        skill_id = conn.execute(
            """
            INSERT INTO skills (name, name_normalized, in_my_cv) VALUES (%s, %s, %s)
            ON CONFLICT (name_normalized) DO UPDATE SET name_normalized = EXCLUDED.name_normalized
            RETURNING skill_id
            """,
            (name, normalized, is_cv_skill(name)),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO offer_skills (offer_id, skill_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (offer_id, skill_id),
        )


def mark_notified(conn, offer_ids):
    offer_ids = list(offer_ids)
    if not offer_ids:
        return 0
    with conn.transaction():
        cur = conn.execute(
            "UPDATE job_offers SET notified_at = now() WHERE offer_id = ANY(%s) AND notified_at IS NULL",
            (offer_ids,),
        )
    return cur.rowcount


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

def query_df(conn, sql, params=None):
    cur = conn.execute(sql, params)
    columns = [d.name for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=columns)


def fetch_notification_candidates(conn, evaluated_ids, threshold):
    """
    Not-yet-notified offers for the daily summary:
    - those evaluated in this run (evaluated_ids), and
    - those above the threshold that were never sent (e.g. Telegram failed on another day).
    Sorted by match_score.
    """
    return query_df(
        conn,
        """
        SELECT offer_id, company, title, link, source, match_score,
               visa_sponsorship_likelihood, role_category, reasoning, notified_at,
               offer_id = ANY(%s) AS evaluated_now
        FROM v_offers
        WHERE notified_at IS NULL
          AND evaluated_at IS NOT NULL
          AND (offer_id = ANY(%s) OR match_score >= %s)
        ORDER BY match_score DESC NULLS LAST, company
        """,
        (list(evaluated_ids), list(evaluated_ids), threshold),
    )
