"""Hybrid local-first, optional cloud LLM diagnostics.

Only compact allow-listed issue evidence is sent to either model. Local Ollama
is preferred when enabled. Cloud fallback is a separate explicit opt-in.
"""
from __future__ import annotations

import json
import logging
import os

import requests

logger = logging.getLogger("trading_aii_guardian.llm_analysis")

INSTRUCTIONS = (
    "You are an operational diagnostics assistant for a read-only trading-signal monitor. "
    "Use only the supplied evidence. Separate observed facts from hypotheses. "
    "Give up to three plausible causes, a confidence level with reasons, and safe "
    "read-only checks to confirm or reject each cause. Do not recommend changing live "
    "strategy parameters, executing trades, deploying code, or claiming profitability. "
    "If evidence is insufficient, say so plainly."
)


def _issue_summary(issue: dict) -> dict:
    evidence = issue.get("evidence") or {}
    allowed = {
        key: evidence[key] for key in (
            "error_count_in_window", "sample_operations", "window_event_count",
            "incomplete_event_count", "sample_components", "verified_decisive_outcomes",
            "wins", "losses", "win_rate_percent", "minimum_sample", "threshold_percent",
            "confidence", "added_files", "modified_files", "deleted_files",
            "function_changes", "health_checked_at", "age_seconds", "error_ratio",
        ) if key in evidence
    }
    return {
        "component": issue.get("component"),
        "symptom": issue.get("symptom"),
        "title": issue.get("title"),
        "severity": issue.get("severity"),
        "evidence": allowed,
    }


def _prompt(summary: dict) -> str:
    return INSTRUCTIONS + "\n\nEvidence JSON:\n" + json.dumps(
        summary, ensure_ascii=False, default=str
    )[:8000]


def _local_analysis(summary: dict) -> str | None:
    url = os.getenv(
        "GUARDIAN_LOCAL_LLM_URL", "http://127.0.0.1:11434/api/generate"
    ).strip()
    model = os.getenv("GUARDIAN_LOCAL_LLM_MODEL", "").strip()
    if not model:
        logger.warning("Local LLM enabled but GUARDIAN_LOCAL_LLM_MODEL is missing")
        return None
    timeout = max(3, int(os.getenv("GUARDIAN_LOCAL_LLM_TIMEOUT_SECONDS", "20")))
    try:
        response = requests.post(
            url,
            json={
                "model": model,
                "prompt": _prompt(summary),
                "stream": False,
                "options": {"temperature": 0.1},
            },
            timeout=timeout,
        )
        response.raise_for_status()
        text = str(response.json().get("response") or "").strip()
        return text[:6000] if text else None
    except Exception as exc:
        logger.warning("Local LLM unavailable (%s); cloud fallback remains separately gated",
                       type(exc).__name__)
        return None


def _cloud_analysis(summary: dict) -> str | None:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("GUARDIAN_ANALYSIS_MODEL", "").strip()
    if not api_key or not model:
        logger.warning("Cloud LLM enabled but OPENAI_API_KEY or GUARDIAN_ANALYSIS_MODEL is missing")
        return None
    try:
        response = requests.post(
            "https://api.openai.com/v1/responses",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "instructions": INSTRUCTIONS,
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
    except Exception as exc:
        logger.error("Optional cloud LLM diagnosis failed (%s)", type(exc).__name__)
        return None


def analyze_issue_with_llm(issue: dict) -> str | None:
    """Prefer local inference; cloud is allowed only with an explicit flag."""
    summary = _issue_summary(issue)
    local_enabled = os.getenv("GUARDIAN_LOCAL_LLM_ENABLED", "false").strip().lower() in {
        "1", "true", "yes"
    }
    cloud_enabled = os.getenv("GUARDIAN_LLM_ANALYSIS_ENABLED", "false").strip().lower() in {
        "1", "true", "yes"
    }
    if local_enabled:
        result = _local_analysis(summary)
        if result:
            return result
        cloud_fallback = os.getenv(
            "GUARDIAN_LLM_CLOUD_FALLBACK_ENABLED", "false"
        ).strip().lower() in {"1", "true", "yes"}
        if not (cloud_enabled and cloud_fallback):
            return None
        logger.warning("Local model unavailable; explicit cloud fallback is enabled")
        return _cloud_analysis(summary)
    if cloud_enabled:
        return _cloud_analysis(summary)
    return None
