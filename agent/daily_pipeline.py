import ast
import hashlib
import re
import sys
import os
import logging
import unicodedata
import pandas as pd
import json
from datetime import date, datetime

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "scraper"))
sys.path.append(os.path.join(os.path.dirname(__file__), "..", "model"))

from jooble_connector import collect_new_offers as collect_jooble_offers
from careerjet_connector import collect_new_offers as collect_careerjet_offers

# Fuentes de ofertas: (nombre, función de recolección, activa).
# Careerjet desactivada: su API legacy está cerrada y la v4 exige IP fija declarada
# (incompatible con GitHub Actions) y sus condiciones no encajan con este uso.
SOURCES = [
    ("Jooble", collect_jooble_offers, True),
    ("Careerjet", collect_careerjet_offers, False),
]
ACTIVE_SOURCES = [(name, fn) for name, fn, enabled in SOURCES if enabled]

from llm_judge import evaluate_offer
from notifier import send_message_telegram

logger = logging.getLogger(__name__)

MATCH_THRESHOLD = 50

# Persistent state: lives in state/ (committed by the GitHub Actions workflow) so that
# each daily run remembers which offers were already evaluated and notified.
STATE_DIR = "state"
PROCESSED_OFFERS_CSV = os.path.join(STATE_DIR, "processed_offers.csv")

COMMON_COLUMNS = [
    "offer_id",
    "company",
    "title",
    "location",
    "description",
    "link",
    "source",
    "date_posted",
    "date_tracked",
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

    return max(0, int(score))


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


def _normalize_text(value):
    """Minúsculas, Unicode NFKC y sin espacios/símbolos (conserva letras coreanas)."""
    if pd.isna(value):
        return ""
    text = unicodedata.normalize("NFKC", str(value)).lower()
    return re.sub(r"[\W_]+", "", text)


def make_offer_id(company, title):
    """
    Identificador estable de una oferta basado en empresa + título normalizados.
    No depende del link, que cambia entre búsquedas y entre fuentes (Jooble/Careerjet).
    """
    key = f"{_normalize_text(company)}|{_normalize_text(title)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def add_offer_ids(df):
    if df.empty:
        df["offer_id"] = pd.Series(dtype=str)
        return df
    df["offer_id"] = [make_offer_id(c, t) for c, t in zip(df["company"], df["title"])]
    return df


def load_processed_history():
    """
    Carga el histórico de ofertas ya evaluadas. Garantiza las columnas `offer_id` y
    `notified_at` ("" = aún no notificada). Filas antiguas sin `notified_at` se marcan
    como "legacy" para no reenviarlas.
    """
    if not (os.path.exists(PROCESSED_OFFERS_CSV) and os.path.getsize(PROCESSED_OFFERS_CSV) > 0):
        return pd.DataFrame(columns=COMMON_COLUMNS + ["notified_at"])

    df = pd.read_csv(PROCESSED_OFFERS_CSV)

    if "date_tracked" in df.columns:
        df["date_tracked"] = pd.to_datetime(df["date_tracked"], errors="coerce").dt.date

    if "offer_id" not in df.columns:
        df["offer_id"] = None
    missing_id = df["offer_id"].isna()
    df.loc[missing_id, "offer_id"] = [
        make_offer_id(c, t) for c, t in zip(df.loc[missing_id, "company"], df.loc[missing_id, "title"])
    ]

    if "notified_at" not in df.columns:
        df["notified_at"] = "legacy"
    df["notified_at"] = df["notified_at"].fillna("").astype(str)

    return df


def save_processed_history(df):
    os.makedirs(STATE_DIR, exist_ok=True)
    df.to_csv(PROCESSED_OFFERS_CSV, index=False)


def mark_offers_notified(offer_ids):
    """Marca como notificadas (con timestamp) las ofertas enviadas a Telegram."""
    offer_ids = set(offer_ids)
    if not offer_ids:
        return
    df = load_processed_history()
    if df.empty:
        return
    mask = df["offer_id"].isin(offer_ids) & (df["notified_at"] == "")
    df.loc[mask, "notified_at"] = datetime.now().isoformat(timespec="seconds")
    save_processed_history(df)
    logger.info("Marcadas %d ofertas como notificadas.", int(mask.sum()))


def unify_offers(source_dfs):
    """
    Normaliza ambas fuentes a un esquema común (con campo `source` y `offer_id`) y las une
    en un único DataFrame en memoria. Estructura única para guardado, web y Telegram.
    """
    frames = []
    for df in source_dfs:
        if df is None or df.empty:
            continue
        frames.append(df.reindex(columns=COMMON_COLUMNS))

    if not frames:
        return pd.DataFrame(columns=COMMON_COLUMNS)

    return add_offer_ids(pd.concat(frames, ignore_index=True))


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


def run_pipeline():
    logger.info("Starting pipeline...")

    # ✅ Asegurar directorios necesarios (IMPORTANTE para GitHub Actions)
    os.makedirs("data/processed", exist_ok=True)
    os.makedirs("docs/data", exist_ok=True)

    # --- 1. Recolección (cada conector persiste su histórico y devuelve SOLO ofertas nuevas de hoy) ---
    df = unify_offers([_safe_collect(name, fn) for name, fn in ACTIVE_SOURCES])
    log_counts_per_source(df, "Recolectadas hoy")

    # --- 2. Limpieza básica y normalización de fechas ---
    # IMPORTANTE: normalizar fechas ANTES del fillna para no convertir fechas ausentes en "N/D"
    if df.empty or "date_tracked" not in df.columns:
        logger.warning("No offers collected today from any source.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    df["date_tracked"] = pd.to_datetime(df["date_tracked"], errors="coerce").dt.date
    today = date.today()

    # --- 3. Filtrar SOLO hoy ---
    df_today = df[df["date_tracked"] == today].copy()
    log_counts_per_source(df_today, "Con fecha de hoy")

    # --- 4. Filtro rápido de keywords ---
    df_today = df_today[df_today.apply(quick_filter, axis=1)]
    log_counts_per_source(df_today, "Tras filtro rápido")

    # La misma oferta llega varias veces (una por keyword y/o por fuente): evaluar solo una
    df_today = df_today.drop_duplicates(subset="offer_id", keep="first")
    log_counts_per_source(df_today, "Únicas por offer_id")

    # --- 5. Cargar histórico procesado (dedupe global por offer_id entre fuentes y días) ---
    df_procesado_previo = load_processed_history()
    ids_ya_evaluados = set(df_procesado_previo["offer_id"].dropna())

    # --- 6. Detectar nuevas (no duplicadas contra el histórico global) ---
    df_nuevas = df_today[~df_today["offer_id"].isin(ids_ya_evaluados)].copy()
    log_counts_per_source(df_nuevas, "Nuevas a evaluar")

    # --- 7. Evaluación ---
    if df_nuevas.empty:
        logger.info("No new offers to evaluate.")
        df_final = df_procesado_previo

    else:
        profile = load_profile()
        resultados = []

        for i, (_, row) in enumerate(df_nuevas.iterrows(), start=1):
            resultado = evaluate_offer(row, profile)
            logger.info(
                "[%d/%d] [%s] %s — %s%%",
                i, len(df_nuevas), row.get("source", "N/D"),
                row.get("company", "N/D"), resultado.get("match_score"),
            )
            resultados.append(resultado)

        eval_df = pd.json_normalize(resultados)

        df_nuevas_evaluadas = pd.concat(
            [df_nuevas.reset_index(drop=True), eval_df.reset_index(drop=True)],
            axis=1
        )

        df_nuevas_evaluadas["match_score"] = df_nuevas_evaluadas.apply(
            compute_match_score, axis=1
        )
        df_nuevas_evaluadas["notified_at"] = ""

        frames = [df for df in (df_procesado_previo, df_nuevas_evaluadas) if not df.empty]
        df_final = pd.concat(frames, ignore_index=True)

        # Deduplicación por offer_id: se conserva la fila original (y su notified_at)
        df_final = df_final.drop_duplicates(subset="offer_id", keep="first")

    # --- 8. Guardado (histórico procesado común, lo consume dashboard/app.py) ---
    if not df_final.empty:
        save_processed_history(df_final)

    df_final = df_final.fillna("N/D")

    if "match_score" not in df_final.columns:
        df_final["match_score"] = 0

    # --- 9. Outputs ---
    df_all_sorted = df_final.sort_values("match_score", ascending=False)

    df_today_final = df_final[df_final["date_tracked"] == today]
    df_today_sorted = df_today_final.sort_values("match_score", ascending=False)

    top_offers = df_today_sorted[
        df_today_sorted["match_score"] >= MATCH_THRESHOLD
    ]

    if not top_offers.empty:
        top_offers.to_csv(
            f"data/processed/alerts_{today}.csv",
            index=False
        )

    logger.info("Done -> %d offers above threshold today.", len(top_offers))
    log_counts_per_source(top_offers, "Sobre el umbral hoy")

    return df_today_sorted, top_offers, df_all_sorted


def _source_counts(df):
    """Resumen 'Fuente: N' a partir de la columna source (vacío si no aplica)."""
    has_counts = df is not None and not df.empty and "source" in df.columns
    counts = df["source"].value_counts() if has_counts else {}
    return " | ".join(f"{name}: {int(counts.get(name, 0))}" for name, _ in ACTIVE_SOURCES)


def _pending(df):
    """Filas que todavía no se han notificado por Telegram."""
    if df is None or df.empty or "notified_at" not in df.columns:
        return df
    return df[df["notified_at"].isin(["", "N/D"])]


def construct_message(df_today_sorted, top_offers):
    """
    Construye el mensaje de Telegram. Solo incluye ofertas de hoy aún no notificadas.
    Devuelve (mensaje, offer_ids_incluidos) para marcarlas como notificadas tras el envío.
    """
    df_today_sorted = _pending(df_today_sorted)
    top_offers = _pending(top_offers)

    header = [
        f"*Daily summary — {date.today()}*",
        f"THRESHOLD = {MATCH_THRESHOLD}%",
        f"New today -> {_source_counts(df_today_sorted)}",
        "",
    ]

    # Caso 1: hay ofertas de hoy que superan el umbral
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

    df_today_sorted, top_offers, _ = run_pipeline()

    export_web_json(df_today_sorted, top_offers)
    logger.info("Web JSON exported to docs/data/offers.json")

    message, notified_ids = construct_message(df_today_sorted, top_offers)

    sent_ok = send_message_telegram(message)
    if sent_ok:
        logger.info("Telegram notification sent successfully.")
        mark_offers_notified(notified_ids)
    else:
        logger.error("Telegram notification FAILED (check notifier logs).")