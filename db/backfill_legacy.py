"""
One-off import of the pre-database history into PostgreSQL.

Walks every version of docs/data/offers.json in the git history
(one per daily run since August 2026) and loads:
- job_offers: each unique offer, with evaluation_version = 1 (no extracted skills)
  and notified_at filled in (they were already sent, so they must not be resent).
- offer_sightings: each day the offer was published.

It is idempotent: it can be run several times without duplicating data.
Usage (from the repo root):  python db/backfill_legacy.py
"""
import json
import logging
import os
import subprocess
import sys
from datetime import date

sys.path.append(os.path.dirname(__file__))
sys.path.append(os.path.join(os.path.dirname(__file__), "..", "agent"))

import database as db

logger = logging.getLogger(__name__)

OFFERS_JSON = "docs/data/offers.json"


def iter_history():
    """Yields (date, offer) for every offer in every historical version of the JSON."""
    commits = subprocess.check_output(
        ["git", "log", "--reverse", "--format=%h", "--", OFFERS_JSON], text=True
    ).split()
    for commit in commits:
        try:
            raw = subprocess.check_output(["git", "show", f"{commit}:{OFFERS_JSON}"])
            payload = json.loads(raw.decode("utf-8"))
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        day = date.fromisoformat(payload.get("generated_at", "")[:10])
        for offer in payload.get("top_offers", []) + payload.get("today_all", []):
            yield day, offer


def legacy_visa_percent(value):
    """
    In the history the visa likelihood appears in three scales depending on the prompt
    version: 0-1 fraction (0.6), 0-10 scale (7.0) and percentage (65). Converted to 0-100.
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v <= 1:
        v *= 100
    elif v <= 10:
        v *= 10
    return db._to_percent(v)


def main():
    from daily_pipeline import make_offer_id  # same offer_id as the pipeline

    offers, sightings = {}, set()
    for day, o in iter_history():
        oid = make_offer_id(o.get("company"), o.get("title"))
        entry = offers.setdefault(oid, {"offer": o, "first": day, "last": day})
        entry["first"] = min(entry["first"], day)
        entry["last"] = max(entry["last"], day)
        sightings.add((oid, day, o.get("source") or "unknown", o.get("link")))

    logger.info("History: %d unique offers, %d sightings.", len(offers), len(sightings))

    with db.get_connection() as conn:
        db.run_migrations(conn)
        with conn.transaction():
            for oid, e in offers.items():
                o = e["offer"]
                company_id = db.upsert_company(conn, o.get("company"))
                conn.execute(
                    """
                    INSERT INTO job_offers (
                        offer_id, company_id, title, first_seen, last_seen,
                        evaluated_at, evaluation_version, role_category,
                        visa_sponsorship_likelihood, match_score, reasoning, notified_at)
                    VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s)
                    ON CONFLICT (offer_id) DO UPDATE SET
                        first_seen = LEAST(job_offers.first_seen, EXCLUDED.first_seen),
                        last_seen  = GREATEST(job_offers.last_seen, EXCLUDED.last_seen),
                        visa_sponsorship_likelihood = EXCLUDED.visa_sponsorship_likelihood
                    WHERE job_offers.evaluation_version = 1
                    """,
                    (
                        oid, company_id, o.get("title") or "Unknown", e["first"], e["last"],
                        e["first"], o.get("role_category"),
                        legacy_visa_percent(o.get("visa_likelihood")), db._to_percent(o.get("match_score")),
                        o.get("reasoning"), e["first"],
                    ),
                )
            for oid, day, source, link in sightings:
                conn.execute(
                    """
                    INSERT INTO offer_sightings (offer_id, seen_on, source, link)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (offer_id, seen_on, source) DO NOTHING
                    """,
                    (oid, day, source, link),
                )
    logger.info("Import completed.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    main()
