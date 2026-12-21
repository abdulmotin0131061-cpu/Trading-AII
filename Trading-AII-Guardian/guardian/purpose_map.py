"""Static purpose and dependency inventory for Trading-AII source modules.

Qualified names preserve same-named methods and nested functions. Ambiguous
simple-name references are reported rather than guessed. This is not proof of
semantic intent or runtime correctness.
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from typing import Any


def _owned_nodes(root: ast.AST) -> list[ast.AST]:
    """Walk one function body without attributing nested scopes to its parent."""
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


def _called_names(node: ast.AST) -> set[str]:
    names = set()
    for child in _owned_nodes(node):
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
    class_names: set[str] = set()
    module_docstring = ast.get_docstring(tree) or ""
    import_names = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            import_names.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            import_names.add(node.module.split(".", 1)[0])
    imports = sorted(import_names)
    top_level_functions = sorted(
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )

    class Collector(ast.NodeVisitor):
        def __init__(self):
            self.scope: list[str] = []

        def visit_ClassDef(self, node: ast.ClassDef):
            class_names.add(".".join(self.scope + [node.name]))
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef):
            self._visit_function(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef):
            self._visit_function(node)

        def _visit_function(self, node):
            qualified = ".".join(self.scope + [node.name])
            doc = ast.get_docstring(node) or ""
            calls = sorted(_called_names(node))
            category, confidence = _purpose(node.name, doc)
            functions[qualified] = {
                "function": node.name,
                "qualified_name": qualified,
                "scope": list(self.scope),
                "line_start": node.lineno,
                "line_end": getattr(node, "end_lineno", node.lineno),
                "docstring": doc[:500],
                "arguments": [arg.arg for arg in node.args.args],
                "async": isinstance(node, ast.AsyncFunctionDef),
                "purpose_category": category,
                "purpose_confidence": confidence,
                "purpose_summary": (
                    doc.strip().splitlines()[0][:240] if doc.strip()
                    else f"Inferred from function name: {category.replace('_', ' ')}"
                ),
                "purpose_summary_source": "DOCSTRING" if doc.strip() else "NAME_HEURISTIC",
                "calls": calls,
                "branch_count": sum(
                    isinstance(x, (ast.If, ast.For, ast.While, ast.Try, ast.Match))
                    for x in _owned_nodes(node)
                ),
                "return_count": sum(isinstance(x, ast.Return) for x in _owned_nodes(node)),
            }
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

    Collector().visit(tree)

    simple_index: dict[str, list[str]] = defaultdict(list)
    for qualified, item in functions.items():
        simple_index[item["function"]].append(qualified)

    callers: Counter[str] = Counter()
    edges = []
    ambiguous_calls = []
    for qualified, item in functions.items():
        for callee in item["calls"]:
            candidates = sorted(simple_index.get(callee, []))
            if len(candidates) == 1 and candidates[0] != qualified:
                callers[candidates[0]] += 1
                edges.append({
                    "caller": qualified,
                    "callee": candidates[0],
                    "resolution": "UNIQUE_SIMPLE_NAME_MATCH",
                })
            elif len(candidates) > 1:
                ambiguous_calls.append({
                    "caller": qualified,
                    "called_name": callee,
                    "candidate_functions": candidates,
                    "resolution": "AMBIGUOUS_NOT_GUESSED",
                })

    observed: Counter[str] = Counter()
    ambiguous_runtime: Counter[str] = Counter()
    for event in runtime_events or []:
        operation = str(event.get("operation") or "")
        if operation in functions:
            observed[operation] += 1
            continue
        tail = operation.rsplit(".", 1)[-1]
        candidates = simple_index.get(tail, [])
        if len(candidates) == 1:
            observed[candidates[0]] += 1
        elif len(candidates) > 1:
            for candidate in candidates:
                ambiguous_runtime[candidate] += 1

    inventory = []
    for qualified, item in functions.items():
        record = dict(item)
        record["static_callers"] = callers[qualified]
        record["runtime_event_count_in_supplied_window"] = observed[qualified]
        record["runtime_observation"] = (
            "OBSERVED" if observed[qualified] else
            "AMBIGUOUS_RUNTIME_MATCH" if ambiguous_runtime[qualified] else
            "NOT_SEEN_IN_WINDOW"
        )
        record["static_reference_status"] = (
            "REFERENCED" if callers[qualified] else
            ("POSSIBLE_ENTRYPOINT_OR_CALLBACK"
             if not item["function"].startswith("_") else "NO_INTERNAL_CALLER_FOUND")
        )
        inventory.append(record)

    return {
        "schema_version": 2,
        "analysis_type": "STATIC_AST_PURPOSE_AND_DEPENDENCY_INVENTORY",
        "semantic_certainty": "HEURISTIC_NOT_PROOF",
        "module_purpose_summary": (
            module_docstring.strip().splitlines()[0][:300]
            if module_docstring.strip() else "No module docstring; module purpose requires human review."
        ),
        "module_docstring_present": bool(module_docstring.strip()),
        "imports": imports,
        "top_level_function_count": len(top_level_functions),
        "top_level_functions": top_level_functions,
        "function_count": len(inventory),
        "class_names": sorted(class_names),
        "dependency_edge_count": len(edges),
        "dependency_edges": edges,
        "ambiguous_call_count": len(ambiguous_calls),
        "ambiguous_calls": ambiguous_calls,
        "functions": sorted(inventory, key=lambda x: (x["line_start"], x["qualified_name"])),
        "notes": [
            "Purpose labels are inferred from function names and docstrings; an AI/human review is needed to confirm intent.",
            "Qualified names preserve same-named methods and nested functions.",
            "Ambiguous simple-name call/runtime references are reported rather than guessed.",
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
    print("Ambiguous call references:", report["ambiguous_call_count"])
    print("Certainty:", report["semantic_certainty"])
    for item in report["functions"]:
        print(f'{item["line_start"]:5} {item["purpose_category"]:28} {item["qualified_name"]}')


if __name__ == "__main__":
    main()
