"""Approval-gated, read-only proposal validation sandbox.

The sandbox does not execute proposed source patches. It pins the source bot
version, evaluator bytes, proposal content and exact historical dataset, then
runs the same deterministic ML feature/outcome replay twice to check
reproducibility. This is not a full strategy backtest or a candidate-code test.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from . import backtest
from .audit_store import save_validation_run
from .code_monitor import fetch_repository_manifest
from .config import settings


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str,
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _source_identity() -> dict[str, str]:
    repository = settings.source_github_repo.strip()
    git_ref = settings.source_github_ref.strip()
    if not repository or not git_ref:
        raise RuntimeError("TRADING_AII_GITHUB_REPO and TRADING_AII_GITHUB_REF are required to pin proposal source version")
    commit_sha, manifest = fetch_repository_manifest(repository, git_ref)
    source_path = "main.py"
    blob_sha = manifest.get(source_path)
    if not blob_sha:
        raise RuntimeError("Pinned GitHub source manifest does not contain main.py")
    evaluator_path = Path(backtest.__file__).resolve()
    evaluator_sha = hashlib.sha256(evaluator_path.read_bytes()).hexdigest()
    return {
        "repository": repository,
        "git_ref": git_ref,
        "commit_sha": commit_sha,
        "source_path": source_path,
        "source_blob_sha": blob_sha,
        "evaluator_sha256": evaluator_sha,
    }


def _proposal_digest(proposal: dict[str, Any]) -> str:
    fields = {
        key: proposal.get(key)
        for key in ("proposal_id", "issue_id", "title", "rationale",
                    "proposed_action", "risk_level", "validation_plan")
    }
    return _canonical_hash(fields)


def run_proposal_sandbox(
    proposal: dict[str, Any], symbol: str, side: str, timeframe: str, *,
    limit: int = 5000, min_train: int = 50, test_window: int = 20,
    learning_rate: float = 0.1, l2: float = 0.01, iterations: int = 300,
) -> dict[str, Any]:
    """Replay the exact same immutable read-only dataset twice after approval."""
    if proposal.get("status") != "approved_for_testing":
        raise PermissionError("Proposal must be approved_for_testing before sandbox validation")
    proposal_id = str(proposal.get("proposal_id") or "")
    if not proposal_id.startswith("guardian-proposal-"):
        raise ValueError("A valid proposal ID is required")

    symbol = symbol.strip().upper()
    side = side.strip().upper()
    timeframe = timeframe.strip()
    if not symbol or len(symbol) > 32 or any(
        ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/_-." for ch in symbol
    ):
        raise ValueError("symbol contains unsupported characters")
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if not timeframe or len(timeframe) > 16:
        raise ValueError("timeframe must be 1-16 characters")

    source = _source_identity()
    rows = backtest.fetch_readonly_training_records(symbol, side, timeframe, limit)
    dataset_hash = _canonical_hash(rows)
    proposal_hash = _proposal_digest(proposal)
    params = {
        "min_train": min_train, "test_window": test_window,
        "learning_rate": learning_rate, "l2": l2, "iterations": iterations,
    }

    first = backtest.run_walk_forward(
        rows, min_train=min_train, test_window=test_window,
        learning_rate=learning_rate, l2=l2, iterations=iterations,
    )
    second = backtest.run_walk_forward(
        rows, min_train=min_train, test_window=test_window,
        learning_rate=learning_rate, l2=l2, iterations=iterations,
    )
    first_hash = _canonical_hash(first)
    second_hash = _canonical_hash(second)
    reproducible = first_hash == second_hash

    evaluation_complete = first.get("status") == "COMPLETED_OUT_OF_SAMPLE_EVALUATION"
    review_ready = reproducible and evaluation_complete
    report = dict(first)
    report.update({
        "evaluation_type": "APPROVED_READ_ONLY_PROPOSAL_REPLAY_SANDBOX",
        "proposal_id": proposal_id,
        "proposal_sha256": proposal_hash,
        "source_version": source,
        "dataset_sha256": dataset_hash,
        "evaluator_sha256": source["evaluator_sha256"],
        "validation_parameters": params,
        "replay_sha256": first_hash,
        "repeat_replay_sha256": second_hash,
        "reproducible": reproducible,
        "sandbox_status": (
            "REPRODUCIBLE_FOR_HUMAN_REVIEW" if review_ready
            else "NON_REPRODUCIBLE_BLOCKED" if not reproducible
            else "INSUFFICIENT_EVALUATION_BLOCKED"
        ),
        "evaluation_complete": evaluation_complete,
        "symbol": symbol, "side": side, "timeframe": timeframe,
        "source": "read_only_completed_trade_history",
        "safety": {
            "source_database_writes": False,
            "broker_orders": False,
            "live_code_or_strategy_changes": False,
            "proposed_patch_executed": False,
            "live_release_approved": False,
        },
        "limitations": list(first.get("limitations", [])) + [
            "This sandbox does not execute a proposed source-code patch; it validates a pinned, deterministic replay of the existing ML feature/outcome evaluator.",
            "The pinned source version is the configured GitHub ref at sandbox start; it is not proof that a separately running bot process is using that commit.",
            "Reproducibility proves identical replay output for this exact data snapshot and configuration, not profitability or future performance.",
        ],
    })
    if settings.audit_database_url:
        save_validation_run(symbol, side, timeframe, report)
        report["persistence_status"] = "SAVED_TO_GUARDIAN_DATABASE"
    else:
        report["persistence_status"] = "NOT_SAVED: GUARDIAN_DATABASE_URL is not configured"
    return report
