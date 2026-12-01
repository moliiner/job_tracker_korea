import logging
import os

import requests
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

TELEGRAM_MAX_LEN = 4096
CHUNK_SAFE_LEN = 3900


def _split_message(text, limit=CHUNK_SAFE_LEN):
    """
    Splits a message into chunks <= limit, respecting line breaks.
    Telegram rejects messages longer than 4096 characters with HTTP 400.
    """
    if len(text) <= limit:
        return [text]

    chunks = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def send_message_telegram(message):
    """
    Sends a message to Telegram, splitting it into chunks if it exceeds the limit.
    If a chunk fails to parse as Markdown, it is retried as plain text.
    Returns True only if ALL chunks were sent successfully.
    """
    token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        logger.error("Telegram: TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is missing. Nothing is sent.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = _split_message(message)

    logger.info("Telegram: sending message in %d chunk(s) (%d characters).", len(chunks), len(message))

    all_ok = True
    for i, chunk in enumerate(chunks, start=1):
        payload = {"chat_id": chat_id, "text": chunk, "parse_mode": "Markdown"}
        try:
            response = requests.post(url, data=payload, timeout=30)
            if response.status_code == 200:
                logger.info("Telegram: chunk %d/%d sent.", i, len(chunks))
                continue
            # Typical failure: unescaped Markdown entities -> retry as plain text
            logger.warning(
                "Telegram: chunk %d/%d failed with HTTP %d (%s). Retrying without Markdown.",
                i, len(chunks), response.status_code, response.text[:200],
            )
            retry = requests.post(
                url,
                data={"chat_id": chat_id, "text": chunk},
                timeout=30,
            )
            ok = retry.status_code == 200
            if ok:
                logger.info("Telegram: chunk %d/%d sent (without Markdown).", i, len(chunks))
            else:
                logger.error("Telegram: chunk %d/%d failed permanently (HTTP %d): %s",
                             i, len(chunks), retry.status_code, retry.text[:200])
            all_ok = all_ok and ok
        except requests.RequestException as exc:
            logger.error("Telegram: network exception on chunk %d/%d: %s", i, len(chunks), exc)
            all_ok = False

    return all_ok
