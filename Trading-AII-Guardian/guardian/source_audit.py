"""Static inventory of source-bot calculation trace coverage.

The inventory is conservative: boundary tracing is not confused with
intermediate formula tracing, and aggregate helpers are identified explicitly.
Qualified names preserve same-named nested functions and class methods.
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
    "_safe_float", "_clamp", "_opinion",
    "_fetch_ml_", "_train_ml_", "ml_predict", "maybe_retrain_",
    "make_final_decision", "calculate_indicators", "_choose_expiry",
    "_choose_best_signal", "_extract_values", "_parse_candle_",
    "get_market_data", "get_batch_market_data", "get_candle_at_time",
)

TRACE_CALL_NAMES = {"record_stage", "trace_step", "timed_stage", "trace_function",
                    "_guardian_formula_trace"}

# These small helpers are intentionally captured in their bounded aggregation
# stage to avoid hundreds/thousands of extra events per scan.
AGGREGATED_HELPERS = {
    "_feature_distance": "_rank_by_similarity",
    "_recency_weight": "_recency_weighted_statistics",
    "_similarity_weight": "_recency_weighted_statistics",
    "_normalise_feature": "build_setup_features",
    "_safe_float": "callers (finite numeric validation)",
    "_clamp": "callers (bounded score/confidence stages)",
    "_opinion": "callers (indicator opinion assembly)",
}


def _owned_nodes(root: ast.AST) -> list[ast.AST]:
    """Walk one scope without attributing nested function bodies to its parent."""
    result = []
    stack = [root]
    while stack:
        node = stack.pop()
        result.append(node)
        for child in ast.iter_child_nodes(node):
            if child is not root and isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                continue
            stack.append(child)
    return result


def _function_nodes(tree: ast.AST) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Return every function keyed by qualified lexical name, never simple name."""
    found: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    class Collector(ast.NodeVisitor):
        def __init__(self) -> None:
            self.scope: list[str] = []

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._visit_function(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._visit_function(node)

        def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            qualified = ".".join(self.scope + [node.name])
            # A lexical path is unique in valid Python source. Keep a defensive
            # line suffix for unusual generated ASTs with duplicate definitions.
            key = qualified if qualified not in found else f"{qualified}@{node.lineno}"
            found[key] = node
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

    Collector().visit(tree)
    return found


def _calls(node: ast.AST) -> set[str]:
    names = set()
    for child in _owned_nodes(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _decorators(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names = set()
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call):
            if isinstance(decorator.func, ast.Name):
                names.add(decorator.func.id)
            elif isinstance(decorator.func, ast.Attribute):
                names.add(decorator.func.attr)
        elif isinstance(decorator, ast.Name):
            names.add(decorator.id)
    return names


def audit_source(source: str) -> dict[str, Any]:
    """Return a conservative, machine-readable calculation trace inventory."""
    tree = ast.parse(source)
    functions = _function_nodes(tree)
    inventory = []
    for qualified, node in sorted(functions.items(), key=lambda item: item[1].lineno):
        name = node.name
        if not name.startswith(CALCULATION_PREFIXES):
            continue
        calls = _calls(node)
        decorators = _decorators(node)
        formula_trace = "_guardian_formula_trace" in calls
        boundary_trace = bool(calls & TRACE_CALL_NAMES) or "trace_function" in decorators
        if formula_trace:
            level = "FORMULA_STEPS_PARTIAL"
        elif qualified == name and name in AGGREGATED_HELPERS:
            # Aggregation ownership is declared only for the known module-level
            # helper. A nested/class method with the same short name must not
            # inherit that classification without its own evidence.
            level = "AGGREGATED_IN_CALLER"
        elif boundary_trace:
            level = "BOUNDARY_ONLY"
        else:
            level = "NOT_INSTRUMENTED"
        inventory.append({
            "function": name,
            "qualified_name": qualified,
            "line": node.lineno,
            "trace_level": level,
            "direct_trace_call": bool(calls & TRACE_CALL_NAMES),
            "decorated_boundary_trace": "trace_function" in decorators,
            "intermediate_formula_capture": False,
            "aggregation_owner": AGGREGATED_HELPERS.get(name) if qualified == name else None,
        })
    counts = {
        "calculation_functions": len(inventory),
        "formula_steps_partial": sum(x["trace_level"] == "FORMULA_STEPS_PARTIAL" for x in inventory),
        "aggregated_in_caller": sum(x["trace_level"] == "AGGREGATED_IN_CALLER" for x in inventory),
        "boundary_only": sum(x["trace_level"] == "BOUNDARY_ONLY" for x in inventory),
        "not_instrumented": sum(x["trace_level"] == "NOT_INSTRUMENTED" for x in inventory),
        "full_intermediate_capture": 0,
    }
    return {
        "schema_version": 3,
        "audit_status": "INCOMPLETE" if inventory else "NO_CALCULATION_FUNCTIONS_FOUND",
        "counts": counts,
        "functions": inventory,
        "notes": [
            "FORMULA_STEPS_PARTIAL means selected intermediate calculations and gates are recorded, not every assignment.",
            "AGGREGATED_IN_CALLER means per-item calculations are captured in bounded batches by the named caller.",
            "BOUNDARY_ONLY records inputs and return values, not internal formula steps.",
            "Qualified lexical names keep same-named methods and nested functions as separate audit entries.",
            "Nested function bodies are not incorrectly counted as trace calls made by their parent function.",
            "No function is classified as fully captured by this static audit.",
            "This is a source inventory, not proof that runtime trace events were delivered.",
        ],
    }


def validate_trace_coverage(report: dict[str, Any], *, fail_on_uninstrumented: bool = False) -> list[str]:
    """Return policy violations; partial/boundary coverage remains visible but honest."""
    violations = []
    counts = report.get("counts", {})
    if fail_on_uninstrumented and counts.get("not_instrumented", 0) > 0:
        names = [item.get("qualified_name", item["function"]) for item in report.get("functions", [])
                 if item.get("trace_level") == "NOT_INSTRUMENTED"]
        violations.append(
            "New/uninstrumented calculation functions require explicit trace coverage: "
            + ", ".join(names[:30])
        )
    return violations


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", default="../main.py",
                        help="Path to Trading-AII main.py (default: ../main.py)")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    parser.add_argument("--fail-on-uninstrumented", action="store_true",
                        help="Fail CI if a calculation function has no direct trace coverage")
    args = parser.parse_args()
    report = audit_source(Path(args.source).read_text(encoding="utf-8"))
    violations = validate_trace_coverage(
        report, fail_on_uninstrumented=args.fail_on_uninstrumented
    )
    if args.json:
        report["policy_violations"] = violations
        print(json.dumps(report, indent=2))
        if violations:
            raise SystemExit(1)
        return
    print("Trading-AII calculation trace coverage")
    print(json.dumps(report["counts"], indent=2))
    print("Status:", report["audit_status"])
    for item in report["functions"]:
        owner = f' [aggregated by {item["aggregation_owner"]}]' if item["aggregation_owner"] else ""
        print(f'{item["trace_level"]:24} {item["qualified_name"]} (line {item["line"]}){owner}')
    print("No function is marked as fully audited by this inventory.")
    if violations:
        for violation in violations:
            print("POLICY FAILURE:", violation)
        raise SystemExit(1)
    if args.fail_on_uninstrumented:
        print("Coverage policy passed: no calculation function is completely uninstrumented.")


if __name__ == "__main__":
    main()
