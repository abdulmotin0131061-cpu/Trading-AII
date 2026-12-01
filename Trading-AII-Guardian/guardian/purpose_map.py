"""Static purpose and dependency inventory for Trading-AII source modules.

This is a conservative AST inventory, not proof of semantic intent or runtime
correctness. Runtime absence means "not observed in the supplied window", not
"broken" or "unused".
"""
from __future__ import annotations

import ast
from collections import Counter
from typing import Any


def _called_names(node: ast.AST) -> set[str]:
    names = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            fn = child.func
            if isinstance(fn, ast.Name):
                names.add(fn.id)
            elif isinstance(fn, ast.Attribute):
                names.add(fn.attr)
    return names


def _purpose(name: str, doc: str) -> tuple[str, str]:
    lower = name.lower()
    rules = [
        (("indicator_",), "indicator_calculation"),
        (("build_", "make_"), "construction_or_decision"),
        (("fetch_", "get_", "request_", "load_"), "data_access"),
        (("save_", "store_", "persist_", "update_"), "persistence_or_update"),
        (("train_", "_fit_", "predict_", "_sigmoid"), "machine_learning"),
        (("find_", "_rank_", "_feature_distance", "_similarity_"), "historical_analysis"),
        (("check_", "validate_", "_parse_", "_is_"), "validation_or_gate"),
        (("send_", "notify_"), "notification"),
        (("run_", "main"), "orchestration"),
    ]
    for prefixes, category in rules:
        if lower.startswith(prefixes):
            return category, "NAME_AND_DOCSTRING_HEURISTIC" if doc else "NAME_HEURISTIC"
    return "other_or_unknown", "DOCSTRING_ONLY" if doc else "UNKNOWN"


def build_purpose_map(source: str, runtime_events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    tree = ast.parse(source)
    functions: dict[str, dict[str, Any]] = {}
    class_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            class_names.add(node.name)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        name = node.name
        doc = ast.get_docstring(node) or ""
        calls = sorted(_called_names(node))
        category, confidence = _purpose(name, doc)
        functions[name] = {
            "function": name,
            "line_start": node.lineno,
            "line_end": getattr(node, "end_lineno", node.lineno),
            "docstring": doc[:500],
            "arguments": [arg.arg for arg in node.args.args],
            "async": isinstance(node, ast.AsyncFunctionDef),
            "purpose_category": category,
            "purpose_confidence": confidence,
            "calls": calls,
            "branch_count": sum(isinstance(x, (ast.If, ast.For, ast.While, ast.Try, ast.Match)) for x in ast.walk(node)),
            "return_count": sum(isinstance(x, ast.Return) for x in ast.walk(node)),
        }

    local_names = set(functions)
    callers: Counter[str] = Counter()
    edges = []
    for name, item in functions.items():
        for callee in item["calls"]:
            if callee in local_names and callee != name:
                callers[callee] += 1
                edges.append({"caller": name, "callee": callee})

    observed: Counter[str] = Counter()
    for event in runtime_events or []:
        operation = str(event.get("operation") or "")
        tail = operation.rsplit(".", 1)[-1]
        if tail in local_names:
            observed[tail] += 1

    inventory = []
    for name, item in functions.items():
        record = dict(item)
        record["static_callers"] = callers[name]
        record["runtime_event_count_in_supplied_window"] = observed[name]
        record["runtime_observation"] = "OBSERVED" if observed[name] else "NOT_SEEN_IN_WINDOW"
        record["static_reference_status"] = (
            "REFERENCED" if callers[name] else
            ("POSSIBLE_ENTRYPOINT_OR_CALLBACK" if not name.startswith("_") else "NO_INTERNAL_CALLER_FOUND")
        )
        inventory.append(record)

    return {
        "schema_version": 1,
        "analysis_type": "STATIC_AST_PURPOSE_AND_DEPENDENCY_INVENTORY",
        "semantic_certainty": "HEURISTIC_NOT_PROOF",
        "function_count": len(inventory),
        "class_names": sorted(class_names),
        "dependency_edge_count": len(edges),
        "dependency_edges": edges,
        "functions": sorted(inventory, key=lambda x: x["line_start"]),
        "notes": [
            "Purpose labels are inferred from function names and docstrings; an AI/human review is needed to confirm intent.",
            "NOT_SEEN_IN_WINDOW does not mean the function is defective; the relevant path may not have executed.",
            "NO_INTERNAL_CALLER_FOUND may indicate a callback, external entrypoint, dynamic reference, or dead code; inspect before removing.",
            "Static call edges do not prove runtime execution order.",
        ],
    }


def main() -> None:
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", default="../main.py",
                        help="Trading-AII source file to inventory")
    parser.add_argument("--json", action="store_true", help="Emit full JSON dependency map")
    args = parser.parse_args()
    report = build_purpose_map(Path(args.source).read_text(encoding="utf-8"))
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print("Trading-AII purpose and dependency inventory")
    print("Functions:", report["function_count"])
    print("Dependency edges:", report["dependency_edge_count"])
    print("Certainty:", report["semantic_certainty"])
    for item in report["functions"]:
        print(f'{item["line_start"]:5} {item["purpose_category"]:28} {item["function"]}')


if __name__ == "__main__":
    main()
