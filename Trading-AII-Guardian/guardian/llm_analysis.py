"""Optional, opt-in LLM assistance for evidence-bound root-cause hypotheses.

Disabled by default. Sends only a compact, redacted issue summary; never sends
API credentials, Telegram tokens, database URLs, raw candles, or source code.
"""
from __future__ import annotations
import json
import logging
import os
import requests

logger = logging.getLogger("trading_aii_guardian.llm_analysis")


def analyze_issue_with_llm(issue: dict) -> str | None:
    if os.getenv("GUARDIAN_LLM_ANALYSIS_ENABLED", "false").strip().lower() not in {"1", "true", "yes"}:
        return None
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("GUARDIAN_ANALYSIS_MODEL", "").strip()
    if not api_key or not model:
        logger.warning("LLM analysis enabled but OPENAI_API_KEY or GUARDIAN_ANALYSIS_MODEL is missing")
        return None

    evidence = issue.get("evidence") or {}
    # Allow-list only diagnostic facts; do not forward arbitrary event payloads.
    allowed = {
        key: evidence[key] for key in (
            "error_count_in_window", "sample_operations", "window_event_count",
            "incomplete_event_count", "sample_components", "verified_decisive_outcomes",
            "wins", "losses", "win_rate_percent", "minimum_sample", "threshold_percent",
            "confidence",
        ) if key in evidence
    }
    summary = {
        "component": issue.get("component"),
        "symptom": issue.get("symptom"),
        "title": issue.get("title"),
        "severity": issue.get("severity"),
        "evidence": allowed,
    }
    instructions = (
        "You are an operational diagnostics assistant for a read-only trading-signal monitor. "
        "Use only the supplied evidence. Separate observed facts from hypotheses. "
        "Give up to three plausible causes, a confidence level with reasons, and safe "
        "read-only checks to confirm or reject each cause. Do not recommend changing live "
        "strategy parameters, executing trades, deploying code, or claiming profitability. "
        "If evidence is insufficient, say so plainly."
    )
    try:
        response = requests.post(
            "https://api.openai.com/v1/responses",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "instructions": instructions,
                "input": json.dumps(summary, ensure_ascii=False, default=str)[:8000],
                "max_output_tokens": 900,
                "store": False,
            },
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
        parts = []
        for item in body.get("output", []):
            if item.get("type") == "message":
                for block in item.get("content", []):
                    if block.get("type") == "output_text" and block.get("text"):
                        parts.append(block["text"])
        text = "\n".join(parts).strip()
        return text[:6000] if text else None
    except Exception:
        logger.exception("Optional LLM diagnosis failed; deterministic diagnostics remain available")
        return None
