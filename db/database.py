"""
Capa de acceso a PostgreSQL (Neon) del job tracker.

- Migraciones: ficheros db/migrations/NNN_*.sql, aplicados en orden y registrados
  en la tabla schema_migrations (cada uno en su propia transacción).
- La base de datos es la fuente de verdad: qué ofertas se han visto, evaluado y notificado.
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
# Conexión y migraciones
# ---------------------------------------------------------------------------

def get_connection():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL no está definida (ver .env o secrets de GitHub).")
    # autocommit: cada sentencia suelta se confirma sola y cada `with conn.transaction()`
    # es una transacción real (sin autocommit serían savepoints de una transacción implícita
    # que no se confirmaría hasta cerrar la conexión).
    return psycopg.connect(url, connect_timeout=30, autocommit=True)


def run_migrations(conn):
    """Aplica en orden las migraciones .sql pendientes. Devuelve las aplicadas."""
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
        logger.info("DB: aplicando migración %s", version)
        with conn.transaction():
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
        newly_applied.append(version)

    return newly_applied


# ---------------------------------------------------------------------------
# Normalización
# ---------------------------------------------------------------------------

def normalize_name(value):
    """Minúsculas, Unicode NFKC y sin espacios/símbolos (conserva letras coreanas)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = unicodedata.normalize("NFKC", str(value)).lower()
    return re.sub(r"[\W_]+", "", text)


def _clean(value):
    """Convierte NaN/'N/D'/'' en None para guardarlos como NULL."""
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if isinstance(value, str) and value.strip() in ("", "N/D", "nan"):
        return None
    return value


def _to_bool(value):
    """true/false/'unknown' del LLM -> True/False/None."""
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
# Escritura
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
    Registra todas las ofertas recogidas hoy: crea las nuevas (first_seen = hoy),
    actualiza last_seen de las ya conocidas y guarda el avistamiento del día.
    `df` debe tener offer_id, company, title, location, description, date_posted, source, link.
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
    """De la lista dada, devuelve las ofertas que todavía no se han evaluado con el LLM."""
    offer_ids = list(offer_ids)
    if not offer_ids:
        return set()
    rows = conn.execute(
        "SELECT offer_id FROM job_offers WHERE offer_id = ANY(%s) AND evaluated_at IS NULL",
        (offer_ids,),
    ).fetchall()
    return {r[0] for r in rows}


def save_evaluation(conn, offer_id, result, match_score):
    """Guarda el resultado del LLM y el score de una oferta, con sus skills (en una transacción)."""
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
# Lectura
# ---------------------------------------------------------------------------

def query_df(conn, sql, params=None):
    cur = conn.execute(sql, params)
    columns = [d.name for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=columns)


def fetch_notification_candidates(conn, evaluated_ids, threshold):
    """
    Ofertas aún no notificadas que van al resumen diario:
    - las evaluadas en esta ejecución (evaluated_ids), y
    - las que superan el umbral pero no se llegaron a enviar (p. ej. Telegram falló otro día).
    Ordenadas por match_score.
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
