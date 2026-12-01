import anthropic
import ast
import hashlib
import sys
import os
import logging
import pandas as pd
import json
from datetime import date, datetime

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "scraper"))
sys.path.append(os.path.join(os.path.dirname(__file__), "..", "model"))
sys.path.append(os.path.join(os.path.dirname(__file__), "..", "db"))

from jooble_connector import collect_offers as collect_jooble_offers
from careerjet_connector import collect_new_offers as collect_careerjet_offers

# Fuentes de ofertas: (nombre, función de recolección, activa).
# Careerjet desactivada: su API legacy está cerrada y la v4 exige IP fija declarada
# (incompatible con GitHub Actions) y sus condiciones no encajan con este uso.
SOURCES = [
    ("Jooble", collect_jooble_offers, True),
    ("Careerjet", collect_careerjet_offers, False),
]
ACTIVE_SOURCES = [(name, fn) for name, fn, enabled in SOURCES if enabled]

import database as db
from llm_judge import evaluate_offer
from notifier import send_message_telegram

logger = logging.getLogger(__name__)

MATCH_THRESHOLD = 50

COMMON_COLUMNS = [
    "offer_id",
    "company",
    "title",
    "location",
    "description",
    "link",
    "source",
    "date_posted",
]

KEYWORDS = [
    "software engineer",
    "backend developer",
    ".NET developer",
    "python developer",
    "full stack developer",
    "java developer",
    "data engineer",
    "ERP developer",
    "ai engineer",
    "software engineer visa sponsorship",
    "developer E-7 visa",
    "data analyst",
]

# Role categories (from llm_judge) and the points each one adds to the match score.
# Core developer roles score highest; data analyst/scientist are a secondary fit.
ROLE_CATEGORY_POINTS = {
    "backend": 15,
    "fullstack": 15,
    "data_engineer": 15,
    "erp_integration": 15,
    "ai_engineer": 15,
    "data_analyst": 10,
    "data_scientist": 10,
}

KOREAN_LOCATION_KEYWORDS = ["korea", "seoul", "pangyo", "gangnam", "incheon", "busan", "seongnam"]

def export_web_json(df_today_sorted, top_offers):
    output_path = "docs/data/offers.json"
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    def offer_to_dict(row):
        return {
            "company": row.get("company", "N/D"),
            "title": row.get("title", "N/D"),
            "link": row.get("link", "N/D"),
            "source": row.get("source", "N/D"),
            "match_score": int(row.get("match_score", 0)),
            "visa_likelihood": row.get("visa_sponsorship_likelihood", "N/D"),
            "role_category": row.get("role_category", "N/D"),
            "reasoning": row.get("reasoning", ""),
        }

    payload = {
        "generated_at": datetime.now().isoformat(),
        "threshold": MATCH_THRESHOLD,
        "top_offers": [offer_to_dict(r) for _, r in top_offers.head(10).iterrows()],
        "today_all": [offer_to_dict(r) for _, r in df_today_sorted.head(20).iterrows()],
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def compute_match_score(row):
    score = 0

    # --- Technologies (25 points) ---
    techs = row.get("technologies_found", [])
    if isinstance(techs, str):
        try:
            techs = ast.literal_eval(techs)
        except:
            techs = []
    score += min(len(techs) * 5, 25)

    # --- Probability of Visa Sponsorship (25 points) ---
    try:
        score += float(row.get("visa_sponsorship_likelihood", 0)) * 0.25
    except:
        pass

    # --- Role Category (15 points) ---
    score += ROLE_CATEGORY_POINTS.get(row.get("role_category"), 0)

    # --- Location (10 points) ---
    location = str(row.get("location", "")).lower()
    if any(k in location for k in KOREAN_LOCATION_KEYWORDS):
        score += 10

    # --- Minimum Salary (5 points) ---
    if row.get("salary_meets_minimum") is True:
        score += 5

    # --- Studies (10 points) ---
    education_match = row.get("education_match")
    if education_match is True or education_match == "unknown":
        # "unknown" counts as neutral-positive: the offer doesn't rule out your profile
        score += 10

    # --- Languages (10 points) ---
    languages = row.get("languages_required", [])
    if isinstance(languages, str):
        try:
            languages = ast.literal_eval(languages)
        except:
            languages = []
    languages_lower = [str(l).lower() for l in languages]

    if "english" in languages_lower:
        score += 5
    if "spanish" in languages_lower or "español" in languages_lower:
        score += 5

    return max(0, min(100, int(score)))


def quick_filter(row):
    try:
        text = f"{row.get('title','')} {row.get('description','')}".lower()
        keywords = [
            "developer", "engineer", "software", "backend", "back-end", "full stack",
            "fullstack", ".net", "c#", "java", "python", "react", "sql", "erp",
            "data", "machine learning", "ai", "개발",
        ]
        return any(k in text for k in keywords)
    except:
        return False


def load_profile():
    with open("data/profile/cv.txt", "r", encoding="utf-8") as f:
        return f.read()


def make_offer_id(company, title):
    """
    Identificador estable de una oferta basado en empresa + título normalizados.
    No depende del link, que cambia entre búsquedas y entre fuentes.
    """
    key = f"{db.normalize_name(company)}|{db.normalize_name(title)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def unify_offers(source_dfs):
    """
    Normaliza las fuentes a un esquema común (con `source` y `offer_id`) y las une
    en un único DataFrame, sin duplicados por offer_id (la misma oferta llega
    una vez por keyword y/o por fuente).
    """
    frames = [df.reindex(columns=COMMON_COLUMNS) for df in source_dfs if df is not None and not df.empty]
    if not frames:
        return pd.DataFrame(columns=COMMON_COLUMNS)

    df = pd.concat(frames, ignore_index=True)
    df["offer_id"] = [make_offer_id(c, t) for c, t in zip(df["company"], df["title"])]
    return df.drop_duplicates(subset="offer_id", keep="first").reset_index(drop=True)


def _safe_collect(source_name, collect_fn):
    """Ejecuta un conector; si falla, lo registra y sigue con las demás fuentes."""
    try:
        return collect_fn(KEYWORDS)
    except Exception:
        logger.exception("%s: fallo al recolectar ofertas. Se continúa sin esta fuente.", source_name)
        return pd.DataFrame()


def log_counts_per_source(df, stage):
    if df.empty or "source" not in df.columns:
        logger.info("[%s] 0 ofertas.", stage)
        return
    counts = ", ".join(f"{src}: {n}" for src, n in df["source"].value_counts().items())
    logger.info("[%s] %d ofertas (%s)", stage, len(df), counts)


def evaluate_new_offers(conn, df_to_evaluate):
    """Evalúa con el LLM, calcula el score y guarda cada oferta en la BD. Devuelve los offer_id evaluados."""
    profile = load_profile()
    evaluated_ids = []

    for i, row in enumerate(df_to_evaluate.to_dict(orient="records"), start=1):
        try:
            result = evaluate_offer(row, profile)
        except anthropic.AuthenticationError:
            logger.error("LLM: ANTHROPIC_API_KEY inválida. Se detiene la evaluación (las ofertas quedan pendientes).")
            break
        except Exception:
            logger.exception("LLM: fallo evaluando '%s'. Se reintentará otro día.", row.get("title"))
            continue
        if result.get("_parse_error"):
            continue

        match_score = compute_match_score({**row, **result})
        db.save_evaluation(conn, row["offer_id"], result, match_score)  # commit por oferta
        evaluated_ids.append(row["offer_id"])
        logger.info(
            "[%d/%d] [%s] %s — %s — %s%%",
            i, len(df_to_evaluate), row.get("source", "N/D"),
            row.get("company", "N/D"), row.get("title", "N/D"), match_score,
        )

    return evaluated_ids


def run_pipeline(conn):
    logger.info("Starting pipeline...")
    os.makedirs("data/processed", exist_ok=True)
    os.makedirs("docs/data", exist_ok=True)
    today = date.today()

    applied = db.run_migrations(conn)
    if applied:
        logger.info("DB: migraciones aplicadas: %s", ", ".join(applied))

    # --- 1. Recolección: todas las ofertas que devuelven hoy las fuentes activas ---
    df = unify_offers([_safe_collect(name, fn) for name, fn in ACTIVE_SOURCES])
    log_counts_per_source(df, "Recolectadas hoy (únicas)")

    # --- 2. Registro en BD: nuevas ofertas, last_seen y avistamiento del día (sin LLM) ---
    if not df.empty:
        db.record_collected_offers(conn, df, today)

    # --- 3. Selección para el LLM: no evaluadas aún y que pasan el filtro rápido ---
    unevaluated = db.get_unevaluated_ids(conn, df["offer_id"]) if not df.empty else set()
    df_to_evaluate = df[df["offer_id"].isin(unevaluated)]
    df_to_evaluate = df_to_evaluate[df_to_evaluate.apply(quick_filter, axis=1)] if not df_to_evaluate.empty else df_to_evaluate
    log_counts_per_source(df_to_evaluate, "Nuevas a evaluar")

    # --- 4. Evaluación (cada oferta se guarda al momento) ---
    evaluated_ids = evaluate_new_offers(conn, df_to_evaluate) if not df_to_evaluate.empty else []

    # --- 5. Salidas: candidatas a notificar, leídas de la BD ---
    candidates = db.fetch_notification_candidates(conn, evaluated_ids, MATCH_THRESHOLD)
    df_today_sorted = candidates[candidates["evaluated_now"]] if not candidates.empty else candidates
    top_offers = candidates[candidates["match_score"] >= MATCH_THRESHOLD] if not candidates.empty else candidates

    if not top_offers.empty:
        top_offers.to_csv(f"data/processed/alerts_{today}.csv", index=False)

    logger.info("Done -> %d evaluated now, %d above threshold pending notification.",
                len(evaluated_ids), len(top_offers))
    return df_today_sorted, top_offers


def _source_counts(df):
    """Resumen 'Fuente: N' a partir de la columna source (vacío si no aplica)."""
    has_counts = df is not None and not df.empty and "source" in df.columns
    counts = df["source"].value_counts() if has_counts else {}
    return " | ".join(f"{name}: {int(counts.get(name, 0))}" for name, _ in ACTIVE_SOURCES)


def construct_message(df_today_sorted, top_offers):
    """
    Construye el mensaje de Telegram con ofertas aún no notificadas.
    Devuelve (mensaje, offer_ids_incluidos) para marcarlas como notificadas tras el envío.
    """
    header = [
        f"*Daily summary — {date.today()}*",
        f"THRESHOLD = {MATCH_THRESHOLD}%",
        f"New today -> {_source_counts(df_today_sorted)}",
        "",
    ]

    # Caso 1: hay ofertas que superan el umbral
    if not top_offers.empty:
        lines = header
        sent = top_offers.head(10)
        for _, row in sent.iterrows():
            lines.append(
                f"🟢 *{row.get('company','N/D')}* — {row.get('title','N/D')} [{row.get('source','N/D')}]\n"
                f"{row.get('link','N/D')}\n"
                f"Match: {row.get('match_score','N/D')}% | Visa: {row.get('visa_sponsorship_likelihood','N/D')}%\n"
                f"_{row.get('reasoning','')}_\n"
            )
        return "\n".join(lines), list(sent["offer_id"])

    # Caso 2: hubo ofertas nuevas hoy, pero ninguna superó el umbral
    if not df_today_sorted.empty:
        lines = header + ["No offers reached the match threshold today. Showing today's top 5 anyway:", ""]
        sent = df_today_sorted.head(5)
        for _, row in sent.iterrows():
            lines.append(
                f"🟠 [{row.get('source','N/D')}] *{row.get('company','N/D')}* — {row.get('title','N/D')} — {row.get('link','N/D')} — Match: {row.get('match_score','N/D')}%"
            )
        return "\n".join(lines), list(sent["offer_id"])

    # Caso 3: no hay ofertas nuevas sin notificar. Aviso corto (no se repiten ofertas antiguas).
    return f"*Daily summary — {date.today()}*\nNo new offers today.", []


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    with db.get_connection() as conn:
        df_today_sorted, top_offers = run_pipeline(conn)

        export_web_json(df_today_sorted, top_offers)
        logger.info("Web JSON exported to docs/data/offers.json")

        message, notified_ids = construct_message(df_today_sorted, top_offers)

        sent_ok = send_message_telegram(message)
        if sent_ok:
            logger.info("Telegram notification sent successfully.")
            logger.info("Marcadas %d ofertas como notificadas.", db.mark_notified(conn, notified_ids))
        else:
            logger.error("Telegram notification FAILED (check notifier logs).")
