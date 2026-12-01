"""Telegram notifications for Guardian; independent of the source bot."""
from __future__ import annotations
import os
import logging
import requests

logger = logging.getLogger("trading_aii_guardian.notifications")


def send_telegram(text: str) -> bool:
    token = os.getenv("GUARDIAN_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("GUARDIAN_TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        logger.warning("Guardian Telegram not configured; notification skipped")
        return False
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
            timeout=12,
        )
        response.raise_for_status()
        return bool(response.json().get("ok"))
    except Exception as exc:
        # Do not log request URLs; Telegram bot tokens are part of the URL path.
        logger.error("Guardian Telegram notification failed (%s)", type(exc).__name__)
        return False
