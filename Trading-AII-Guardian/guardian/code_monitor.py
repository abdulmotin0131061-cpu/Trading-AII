"""Read-only GitHub file and function change detector.

It records complete Git tree manifests in Guardian's own database. It never
checks out, edits, merges, deploys, or rolls back source code.
"""
from __future__ import annotations

import ast
import hashlib
from typing import Any
from urllib.parse import quote

import requests

from .audit_store import latest_code_snapshot, save_code_snapshot
from .config import settings


API = "https://api.github.com"


def _headers(raw: bool = False) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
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


def fetch_source_file(repository: str, commit_sha: str, path: str) -> str:
    """Fetch bounded source text from an immutable GitHub commit."""
    parts = path.split("/") if isinstance(path, str) else []
    if (not path or path.startswith("/") or "\\" in path or "\x00" in path
            or any(part in {"", ".", ".."} for part in parts)):
        raise ValueError("Source path must be a normalized repository-relative path")
    safe_repo = quote(repository, safe="/")
    safe_path = quote(path, safe="/")
    response = requests.get(
        f"{API}/repos/{safe_repo}/contents/{safe_path}?ref={quote(commit_sha, safe='')}",
        headers=_headers(raw=True), timeout=20,
    )
    response.raise_for_status()
    source = response.text
    if len(source.encode("utf-8")) > 2_000_000:
        raise RuntimeError(f"Python source too large for purpose/function audit: {path}")
    return source


def fetch_function_hashes(repository: str, commit_sha: str, path: str) -> dict[str, str]:
    """Fetch one Python file at an immutable commit and hash each function body."""
    source = fetch_source_file(repository, commit_sha, path)
    tree = ast.parse(source, filename=path)
    hashes: dict[str, str] = {}

    class FunctionVisitor(ast.NodeVisitor):
        def __init__(self):
            self.scope: list[str] = []

        def visit_ClassDef(self, node):
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        def visit_FunctionDef(self, node):
            self._visit_function(node)

        def visit_AsyncFunctionDef(self, node):
            self._visit_function(node)

        def _visit_function(self, node):
            self.scope.append(node.name)
            qualified = ".".join(self.scope)
            segment = ast.get_source_segment(source, node) or ""
            hashes[qualified] = hashlib.sha256(segment.encode("utf-8")).hexdigest()
            self.generic_visit(node)
            self.scope.pop()

    FunctionVisitor().visit(tree)
    return hashes


def _normalise_snapshot(manifest: dict[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    if "files" in manifest and isinstance(manifest.get("files"), dict):
        files = manifest.get("files") or {}
        functions = manifest.get("functions") or {}
        return files, functions
    # Legacy file-only snapshots remain readable.
    return manifest, {}


def check_source_changes() -> dict[str, Any] | None:
    """Report file and selected Python-function changes after a baseline exists."""
    repository = settings.source_github_repo.strip()
    git_ref = settings.source_github_ref.strip() or "main"
    if not repository:
        return None
    if repository.count("/") != 1 or any(part in {"", ".", ".."} for part in repository.split("/")):
        raise ValueError("TRADING_AII_GITHUB_REPO must be owner/repository")

    commit_sha, current_files = fetch_repository_manifest(repository, git_ref)
    previous = latest_code_snapshot(repository, git_ref)
    python_paths = [
        item.strip() for item in settings.source_github_python_paths.split(",") if item.strip()
    ]
    if previous is None:
        function_baseline = {
            path: fetch_function_hashes(repository, commit_sha, path)
            for path in python_paths if path in current_files
        }
        save_code_snapshot(repository, git_ref, commit_sha,
                           {"files": current_files, "functions": function_baseline})
        return None

    old_files, old_functions = _normalise_snapshot(previous["file_manifest"] or {})
    missing_function_baseline = any(
        path in current_files and path not in old_functions for path in python_paths
    )
    if previous.get("commit_sha") == commit_sha and old_files == current_files and not missing_function_baseline:
        return None

    added = sorted(set(current_files) - set(old_files))
    deleted = sorted(set(old_files) - set(current_files))
    modified = sorted(
        path for path in set(current_files) & set(old_files)
        if current_files[path] != old_files[path]
    )
    changed_paths = added + modified + deleted
    current_functions = dict(old_functions)
    function_changes = []
    for path in python_paths:
        if path not in current_files:
            new_hashes = {}
            if path not in old_functions:
                continue
        elif path in changed_paths or path not in old_functions:
            new_hashes = fetch_function_hashes(repository, commit_sha, path)
        else:
            continue
        old_hashes = old_functions.get(path, {})
        if old_hashes:
            new_names, old_names = set(new_hashes), set(old_hashes)
            function_changes.append({
                "path": path,
                "added_functions": sorted(new_names - old_names),
                "deleted_functions": sorted(old_names - new_names),
                "modified_functions": sorted(
                    name for name in new_names & old_names
                    if new_hashes[name] != old_hashes[name]
                ),
                "baseline_available": True,
            })
        else:
            function_changes.append({
                "path": path, "added_functions": [], "deleted_functions": [],
                "modified_functions": [], "baseline_available": False,
                "note": "Function baseline created; comparison starts on the next commit.",
            })
        if path in current_files:
            current_functions[path] = new_hashes
        else:
            current_functions.pop(path, None)

    if (previous.get("commit_sha") == commit_sha and old_files == current_files
            and not missing_function_baseline):
        return None
    save_code_snapshot(repository, git_ref, commit_sha,
                       {"files": current_files, "functions": current_functions})
    if not changed_paths:
        return None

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
            "function_changes": function_changes,
            "changed_file_list_truncated": len(changed_paths) > 150,
            "total_changed_files": len(changed_paths),
            "action_taken": "snapshot_only_no_code_changed_no_deployment",
            "confidence": "exact Git blob SHA and selected Python AST function SHA comparison",
        },
    }
