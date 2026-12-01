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

# Job sources: (name, collect function, enabled).
# Careerjet is disabled: its legacy API is closed and v4 requires a declared fixed IP
# (not possible on GitHub Actions), and its terms do not fit this use case.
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
            "company": row.get("company", "N/A"),
            "title": row.get("title", "N/A"),
            "link": row.get("link", "N/A"),
            "source": row.get("source", "N/A"),
            "match_score": int(row.get("match_score", 0)),
            "visa_likelihood": row.get("visa_sponsorship_likelihood", "N/A"),
            "role_category": row.get("role_category", "N/A"),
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
    Stable offer identifier based on the normalized company + title.
    It does not depend on the link, which changes between searches and sources.
    """
    key = f"{db.normalize_name(company)}|{db.normalize_name(title)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def unify_offers(source_dfs):
    """
    Normalizes the sources to a common schema (with `source` and `offer_id`) and merges
    them into a single DataFrame without offer_id duplicates (the same offer arrives
    once per keyword and/or per source).
    """
    frames = [df.reindex(columns=COMMON_COLUMNS) for df in source_dfs if df is not None and not df.empty]
    if not frames:
        return pd.DataFrame(columns=COMMON_COLUMNS)

    df = pd.concat(frames, ignore_index=True)
    df["offer_id"] = [make_offer_id(c, t) for c, t in zip(df["company"], df["title"])]
    return df.drop_duplicates(subset="offer_id", keep="first").reset_index(drop=True)


def _safe_collect(source_name, collect_fn):
    """Runs a connector; if it fails, logs the error and continues with the other sources."""
    try:
        return collect_fn(KEYWORDS)
    except Exception:
        logger.exception("%s: failed to collect offers. Continuing without this source.", source_name)
        return pd.DataFrame()


def log_counts_per_source(df, stage):
    if df.empty or "source" not in df.columns:
        logger.info("[%s] 0 offers.", stage)
        return
    counts = ", ".join(f"{src}: {n}" for src, n in df["source"].value_counts().items())
    logger.info("[%s] %d offers (%s)", stage, len(df), counts)


def evaluate_new_offers(conn, df_to_evaluate):
    """Evaluates offers with the LLM, computes the score and saves each one to the DB. Returns the evaluated offer_ids."""
    profile = load_profile()
    evaluated_ids = []

    for i, row in enumerate(df_to_evaluate.to_dict(orient="records"), start=1):
        try:
            result = evaluate_offer(row, profile)
        except anthropic.AuthenticationError:
            logger.error("LLM: invalid ANTHROPIC_API_KEY. Stopping evaluation (offers stay pending).")
            break
        except Exception:
            logger.exception("LLM: failed to evaluate '%s'. It will be retried another day.", row.get("title"))
            continue
        if result.get("_parse_error"):
            continue

        match_score = compute_match_score({**row, **result})
        db.save_evaluation(conn, row["offer_id"], result, match_score)  # committed per offer
        evaluated_ids.append(row["offer_id"])
        logger.info(
            "[%d/%d] [%s] %s — %s — %s%%",
            i, len(df_to_evaluate), row.get("source", "N/A"),
            row.get("company", "N/A"), row.get("title", "N/A"), match_score,
        )

    return evaluated_ids


def run_pipeline(conn):
    logger.info("Starting pipeline...")
    os.makedirs("data/processed", exist_ok=True)
    os.makedirs("docs/data", exist_ok=True)
    today = date.today()

    applied = db.run_migrations(conn)
    if applied:
        logger.info("DB: migrations applied: %s", ", ".join(applied))

    # --- 1. Collection: every offer returned today by the active sources ---
    df = unify_offers([_safe_collect(name, fn) for name, fn in ACTIVE_SOURCES])
    log_counts_per_source(df, "Collected today (unique)")

    # --- 2. Record in the DB: new offers, last_seen and today's sighting (no LLM) ---
    if not df.empty:
        db.record_collected_offers(conn, df, today)

    # --- 3. Pick offers for the LLM: not evaluated yet and passing the quick filter ---
    unevaluated = db.get_unevaluated_ids(conn, df["offer_id"]) if not df.empty else set()
    df_to_evaluate = df[df["offer_id"].isin(unevaluated)]
    df_to_evaluate = df_to_evaluate[df_to_evaluate.apply(quick_filter, axis=1)] if not df_to_evaluate.empty else df_to_evaluate
    log_counts_per_source(df_to_evaluate, "New to evaluate")

    # --- 4. Evaluation (each offer is saved right away) ---
    evaluated_ids = evaluate_new_offers(conn, df_to_evaluate) if not df_to_evaluate.empty else []

    # --- 5. Outputs: notification candidates, read from the DB ---
    candidates = db.fetch_notification_candidates(conn, evaluated_ids, MATCH_THRESHOLD)
    df_today_sorted = candidates[candidates["evaluated_now"]] if not candidates.empty else candidates
    top_offers = candidates[candidates["match_score"] >= MATCH_THRESHOLD] if not candidates.empty else candidates

    if not top_offers.empty:
        top_offers.to_csv(f"data/processed/alerts_{today}.csv", index=False)

    logger.info("Done -> %d evaluated now, %d above threshold pending notification.",
                len(evaluated_ids), len(top_offers))
    return df_today_sorted, top_offers


def _source_counts(df):
    """'Source: N' summary built from the source column (zero counts if not applicable)."""
    has_counts = df is not None and not df.empty and "source" in df.columns
    counts = df["source"].value_counts() if has_counts else {}
    return " | ".join(f"{name}: {int(counts.get(name, 0))}" for name, _ in ACTIVE_SOURCES)


def construct_message(df_today_sorted, top_offers):
    """
    Builds the Telegram message with offers that have not been notified yet.
    Returns (message, included_offer_ids) so they can be marked as notified after sending.
    """
    header = [
        f"*Daily summary — {date.today()}*",
        f"THRESHOLD = {MATCH_THRESHOLD}%",
        f"New today -> {_source_counts(df_today_sorted)}",
        "",
    ]

    # Case 1: some offers reach the threshold
    if not top_offers.empty:
        lines = header
        sent = top_offers.head(10)
        for _, row in sent.iterrows():
            lines.append(
                f"🟢 *{row.get('company','N/A')}* — {row.get('title','N/A')} [{row.get('source','N/A')}]\n"
                f"{row.get('link','N/A')}\n"
                f"Match: {row.get('match_score','N/A')}% | Visa: {row.get('visa_sponsorship_likelihood','N/A')}%\n"
                f"_{row.get('reasoning','')}_\n"
            )
        return "\n".join(lines), list(sent["offer_id"])

    # Case 2: there were new offers today, but none reached the threshold
    if not df_today_sorted.empty:
        lines = header + ["No offers reached the match threshold today. Showing today's top 5 anyway:", ""]
        sent = df_today_sorted.head(5)
        for _, row in sent.iterrows():
            lines.append(
                f"🟠 [{row.get('source','N/A')}] *{row.get('company','N/A')}* — {row.get('title','N/A')} — {row.get('link','N/A')} — Match: {row.get('match_score','N/A')}%"
            )
        return "\n".join(lines), list(sent["offer_id"])

    # Case 3: no new un-notified offers. Short notice (old offers are not repeated).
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
            logger.info("Marked %d offers as notified.", db.mark_notified(conn, notified_ids))
        else:
            logger.error("Telegram notification FAILED (check notifier logs).")
