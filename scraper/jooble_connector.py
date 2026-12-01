import logging
import os

import pandas as pd
import requests
from dotenv import load_dotenv
from datetime import datetime

load_dotenv()
API_KEY = os.getenv("JOOBLE_API_KEY")

logger = logging.getLogger(__name__)


def fetch_jooble_offers(keywords, location="Seoul, South Korea"):
    url = f"https://jooble.org/api/{API_KEY}"
    payload = {"keywords": keywords, "location": location, "radius": "40"}
    response = requests.post(url, json=payload, timeout=30)
    response.raise_for_status()
    return response.json().get("jobs", [])


def offers_to_dataframe(offers):
    rows = []
    today_str = datetime.today().strftime("%Y-%m-%d")

    for o in offers:
        rows.append({
            "company": o.get("company", "N/A"),
            "title": o.get("title", "N/A"),
            "location": o.get("location", "N/A"),
            "description": o.get("snippet", "N/A"),
            "link": o.get("link", "N/A"),
            "source": "Jooble",
            "date_posted": o.get("updated", "N/A"),
            "date_tracked": today_str
        })

    return pd.DataFrame(rows)


def is_korean_location(location_text):
    if pd.isna(location_text):
        return False
    korea_keywords = ["korea", "seoul", "pangyo", "gangnam", "incheon", "busan"]
    return any(p in str(location_text).lower() for p in korea_keywords)


def collect_offers(keywords_list):
    """
    Queries Jooble with each keyword and returns ALL of today's offers in Korea
    (no history of its own: the database decides which ones are new and records
    daily sightings of known ones).
    """
    all_dfs = []
    for kw in keywords_list:
        # A failing search (e.g. HTTP 429 rate limit) only loses that keyword, not the whole day
        try:
            all_dfs.append(offers_to_dataframe(fetch_jooble_offers(kw)))
        except requests.RequestException as exc:
            # Log only the status/error type: the request URL contains the API key
            status = getattr(exc.response, "status_code", None) or type(exc).__name__
            logger.warning("Jooble: search '%s' failed (%s). Skipping this keyword.", kw, status)
    df = pd.concat(all_dfs, ignore_index=True) if all_dfs else pd.DataFrame()

    if df.empty:
        logger.warning("Jooble: 0 offers received from the API.")
        return pd.DataFrame()

    df = df[df["location"].apply(is_korean_location)]
    logger.info("Jooble: %d offers after the location filter.", len(df))
    return df.reset_index(drop=True)
