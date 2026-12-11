"""Periodic runtime-aware purpose inventory for configured source Python files."""
from __future__ import annotations

from typing import Any

from .audit_store import latest_purpose_inventory, save_purpose_inventory
from .code_monitor import fetch_repository_manifest, fetch_source_file
from .config import settings
from .purpose_map import build_purpose_map


def refresh_purpose_inventories(
    runtime_events: list[dict[str, Any]] | None = None,
    runtime_window_hours: int = 24,
) -> list[dict[str, Any]]:
    """Build and persist purpose/dependency maps at an immutable Git commit."""
    repository = settings.source_github_repo.strip()
    git_ref = settings.source_github_ref.strip() or "main"
    if not repository:
        return []
    paths = [
        path.strip() for path in settings.source_github_python_paths.split(",")
        if path.strip()
    ]
    if not paths:
        return []

    commit_sha, manifest = fetch_repository_manifest(repository, git_ref)
    results = []
    for path in paths:
        if path not in manifest:
            results.append({
                "source_path": path,
                "status": "source_file_not_found",
                "commit_sha": commit_sha,
            })
            continue
        source = fetch_source_file(repository, commit_sha, path)
        event_window = runtime_events or []
        inventory = build_purpose_map(source, runtime_events=event_window)
        inventory["runtime_observation_window_hours"] = max(1, int(runtime_window_hours))
        inventory["runtime_event_count_in_window"] = len(event_window)
        previous = latest_purpose_inventory(repository, git_ref, path)
        previous_commit = previous.get("commit_sha") if previous else None
        old_inventory = (previous or {}).get("inventory") or {}
        old_functions = {
            item.get("qualified_name"): item
            for item in old_inventory.get("functions", [])
            if item.get("qualified_name")
        }
        new_functions = {
            item.get("qualified_name"): item
            for item in inventory.get("functions", [])
            if item.get("qualified_name")
        }
        code_version_changed = bool(previous_commit and previous_commit != commit_sha)
        function_changes = {
            "added": sorted(set(new_functions) - set(old_functions)) if code_version_changed else [],
            "deleted": sorted(set(old_functions) - set(new_functions)) if code_version_changed else [],
            "purpose_category_changed": sorted(
                name for name in set(old_functions) & set(new_functions)
                if old_functions[name].get("purpose_category")
                != new_functions[name].get("purpose_category")
            ) if code_version_changed else [],
        }
        save_purpose_inventory(repository, git_ref, path, commit_sha, inventory)
        functions = inventory.get("functions", [])
        results.append({
            "source_path": path,
            "status": "updated",
            "commit_sha": commit_sha,
            "function_count": inventory.get("function_count", 0),
            "dependency_edge_count": inventory.get("dependency_edge_count", 0),
            "ambiguous_call_count": inventory.get("ambiguous_call_count", 0),
            "runtime_observation_window_hours": inventory["runtime_observation_window_hours"],
            "runtime_event_count_in_window": inventory["runtime_event_count_in_window"],
            "runtime_observed_count": sum(
                item.get("runtime_observation") == "OBSERVED" for item in functions
            ),
            "runtime_ambiguous_count": sum(
                item.get("runtime_observation") == "AMBIGUOUS_RUNTIME_MATCH"
                for item in functions
            ),
            "not_seen_in_window_count": sum(
                item.get("runtime_observation") == "NOT_SEEN_IN_WINDOW"
                for item in functions
            ),
            "code_version_changed": code_version_changed,
            "function_changes": function_changes,
            "semantic_certainty": inventory.get("semantic_certainty"),
        })
    return results
