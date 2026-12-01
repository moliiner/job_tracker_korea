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
            "company": o.get("company", "N/D"),
            "title": o.get("title", "N/D"),
            "location": o.get("location", "N/D"),
            "description": o.get("snippet", "N/D"),
            "link": o.get("link", "N/D"),
            "source": "Jooble",
            "date_posted": o.get("updated", "N/D"),
            "date_tracked": today_str
        })

    return pd.DataFrame(rows)


def is_korean_location(location_text):
    if pd.isna(location_text):
        return False
    palabras_clave = ["korea", "seoul", "pangyo", "gangnam", "incheon", "busan"]
    return any(p in str(location_text).lower() for p in palabras_clave)


def collect_offers(keywords_list):
    """
    Consulta Jooble con cada keyword y devuelve TODAS las ofertas de Corea de hoy
    (sin histórico propio: la base de datos decide cuáles son nuevas y registra
    los avistamientos diarios de las ya conocidas).
    """
    all_dfs = [offers_to_dataframe(fetch_jooble_offers(kw)) for kw in keywords_list]
    df = pd.concat(all_dfs, ignore_index=True) if all_dfs else pd.DataFrame()

    if df.empty:
        logger.warning("Jooble: 0 ofertas recibidas de la API.")
        return pd.DataFrame()

    df = df[df["location"].apply(is_korean_location)]
    logger.info("Jooble: %d ofertas tras filtro de localización.", len(df))
    return df.reset_index(drop=True)
