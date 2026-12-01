"""Read-only GitHub source change detector.

It records complete Git tree manifests in Guardian's own database. It never
checks out, edits, merges, deploys, or rolls back source code.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import requests

from .audit_store import latest_code_snapshot, save_code_snapshot
from .config import settings


API = "https://api.github.com"


def _headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Trading-AII-Guardian",
    }
    if settings.source_github_token:
        headers["Authorization"] = f"Bearer {settings.source_github_token}"
    return headers


def fetch_repository_manifest(repository: str, git_ref: str) -> tuple[str, dict[str, str]]:
    """Fetch a complete tree; fail closed if GitHub says it was truncated."""
    safe_repo = quote(repository, safe="/")
    safe_ref = quote(git_ref, safe="")
    ref_response = requests.get(
        f"{API}/repos/{safe_repo}/commits/{safe_ref}",
        headers=_headers(), timeout=15,
    )
    ref_response.raise_for_status()
    ref_data = ref_response.json()
    commit_sha = ref_data.get("sha")
    tree_sha = (ref_data.get("commit") or {}).get("tree", {}).get("sha")
    if not commit_sha or not tree_sha:
        raise ValueError("GitHub response did not include commit and tree identifiers")

    tree_response = requests.get(
        f"{API}/repos/{safe_repo}/git/trees/{tree_sha}?recursive=1",
        headers=_headers(), timeout=25,
    )
    tree_response.raise_for_status()
    tree_data = tree_response.json()
    if tree_data.get("truncated"):
        raise RuntimeError("GitHub tree response was truncated; snapshot not updated")
    manifest = {
        item["path"]: item["sha"]
        for item in tree_data.get("tree", [])
        if item.get("type") == "blob" and item.get("path") and item.get("sha")
    }
    if not manifest:
        raise RuntimeError("GitHub returned an empty source manifest; snapshot not updated")
    return commit_sha, manifest


def check_source_changes() -> dict[str, Any] | None:
    """Return one evidence-backed change finding, or None for baseline/no change."""
    repository = settings.source_github_repo.strip()
    git_ref = settings.source_github_ref.strip() or "main"
    if not repository:
        return None
    if repository.count("/") != 1 or any(part in {"", ".", ".."} for part in repository.split("/")):
        raise ValueError("TRADING_AII_GITHUB_REPO must be owner/repository")

    commit_sha, current_manifest = fetch_repository_manifest(repository, git_ref)
    previous = latest_code_snapshot(repository, git_ref)
    # Only complete, successful fetches are saved. Avoid duplicate DB rows
    # when the repository has not changed since the last poll.
    if previous is None:
        save_code_snapshot(repository, git_ref, commit_sha, current_manifest)
        return None

    old_manifest = previous["file_manifest"] or {}
    if previous.get("commit_sha") == commit_sha and old_manifest == current_manifest:
        return None
    save_code_snapshot(repository, git_ref, commit_sha, current_manifest)
    added = sorted(set(current_manifest) - set(old_manifest))
    deleted = sorted(set(old_manifest) - set(current_manifest))
    modified = sorted(
        path for path in set(current_manifest) & set(old_manifest)
        if current_manifest[path] != old_manifest[path]
    )
    if not (added or deleted or modified):
        return None

    changed_paths = (added + modified + deleted)
    return {
        "component": "source_code.change_detection",
        "symptom": f"new_commit_{commit_sha[:12]}",
        "title": f"Trading-AII source code changed on {git_ref}",
        "severity": "info",
        "evidence": {
            "repository": repository,
            "git_ref": git_ref,
            "previous_commit": previous["commit_sha"],
            "current_commit": commit_sha,
            "added_file_count": len(added),
            "modified_file_count": len(modified),
            "deleted_file_count": len(deleted),
            "added_files": added[:50],
            "modified_files": modified[:50],
            "deleted_files": deleted[:50],
            "changed_file_list_truncated": len(changed_paths) > 150,
            "total_changed_files": len(changed_paths),
            "action_taken": "snapshot_only_no_code_changed_no_deployment",
            "confidence": "exact Git blob SHA comparison from complete Git tree",
        },
    }
