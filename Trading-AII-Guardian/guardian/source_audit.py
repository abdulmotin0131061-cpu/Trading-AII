"""Static inventory of source-bot calculation tracing coverage.

This tool deliberately distinguishes function-boundary/output traces from
intermediate-formula traces. It never labels a calculation fully audited merely
because a caller records its final return value.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any

CALCULATION_PREFIXES = (
    "indicator_", "_wilder_", "_atr_", "_closed_", "_sort_",
    "_normalise_", "build_setup_", "_feature_", "_fast_historical_",
    "_rank_by_", "_select_top_", "_recency_", "_similarity_",
    "_classify_evidence_", "find_similar_", "_sigmoid", "_fit_logistic_",
    "_fetch_ml_", "_train_ml_", "ml_predict", "maybe_retrain_",
    "make_final_decision", "calculate_indicators", "_choose_expiry",
    "_choose_best_signal", "_extract_values", "_parse_candle_",
    "get_market_data", "get_batch_market_data", "get_candle_at_time",
)

TRACE_CALL_NAMES = {"record_stage", "trace_step", "timed_stage", "trace_function"}


def _function_nodes(tree: ast.AST) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    found: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found[node.name] = node
    return found


def _calls(node: ast.AST) -> set[str]:
    names = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def audit_source(source: str) -> dict[str, Any]:
    """Return a conservative, machine-readable calculation trace inventory."""
    tree = ast.parse(source)
    functions = _function_nodes(tree)
    trace_calls = {
        name for name, node in functions.items()
        if _calls(node) & TRACE_CALL_NAMES
    }
    inventory = []
    for name, node in sorted(functions.items(), key=lambda item: item[1].lineno):
        if not name.startswith(CALCULATION_PREFIXES):
            continue
        direct_trace = bool(_calls(node) & TRACE_CALL_NAMES)
        # A trace in a caller is not proof that internal formula steps are traced.
        inventory.append({
            "function": name,
            "line": node.lineno,
            "trace_level": "BOUNDARY_ONLY" if direct_trace else "NOT_INSTRUMENTED",
            "direct_trace_call": direct_trace,
            "intermediate_formula_capture": False,
        })
    counts = {
        "calculation_functions": len(inventory),
        "boundary_only": sum(x["trace_level"] == "BOUNDARY_ONLY" for x in inventory),
        "not_instrumented": sum(x["trace_level"] == "NOT_INSTRUMENTED" for x in inventory),
        "full_intermediate_capture": 0,
    }
    return {
        "schema_version": 1,
        "audit_status": "INCOMPLETE" if inventory else "NO_CALCULATION_FUNCTIONS_FOUND",
        "counts": counts,
        "functions": inventory,
        "notes": [
            "Output traces emitted by a caller do not expose hidden intermediate formula values.",
            "No function is classified as fully captured by this static audit.",
            "This is a source inventory, not proof that runtime trace events were delivered.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", default="../main.py",
                        help="Path to Trading-AII main.py (default: ../main.py)")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args()
    report = audit_source(Path(args.source).read_text(encoding="utf-8"))
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print("Trading-AII calculation trace coverage")
    print(json.dumps(report["counts"], indent=2))
    print("Status:", report["audit_status"])
    for item in report["functions"]:
        print(f'{item["trace_level"]:18} {item["function"]} (line {item["line"]})')
    print("No function is marked as fully audited by this inventory.")


if __name__ == "__main__":
    main()
