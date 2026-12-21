import unittest
from types import SimpleNamespace
from unittest.mock import patch

from guardian import code_monitor


class CodeMonitorTests(unittest.TestCase):
    def test_first_complete_snapshot_is_baseline_without_alert(self):
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="owner/repo", source_github_ref="main",
            source_github_python_paths="main.py", source_github_token=""
        )), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-a", {"main.py": "blob-a"})), \
             patch.object(code_monitor, "fetch_function_hashes", return_value={"run": "fn-a"}), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=None), \
             patch.object(code_monitor, "save_code_snapshot") as save:
            self.assertIsNone(code_monitor.check_source_changes())
        save.assert_called_once_with("owner/repo", "main", "commit-a",
                                     {"files": {"main.py": "blob-a"},
                                      "functions": {"main.py": {"run": "fn-a"}}})

    def test_detects_added_modified_and_deleted_files(self):
        previous = {
            "commit_sha": "commit-old",
            "file_manifest": {"files": {"main.py": "old-main", "old.py": "old-file"},
                              "functions": {"main.py": {"run": "fn-old"}}},
        }
        current = {"main.py": "new-main", "new.py": "new-file"}
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="owner/repo", source_github_ref="main",
            source_github_python_paths="main.py", source_github_token=""
        )), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-new", current)), \
             patch.object(code_monitor, "fetch_function_hashes", return_value={"run": "fn-new", "helper": "fn-h"}), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=previous), \
             patch.object(code_monitor, "save_code_snapshot"):
            finding = code_monitor.check_source_changes()
        evidence = finding["evidence"]
        self.assertEqual(evidence["added_files"], ["new.py"])
        self.assertEqual(evidence["modified_files"], ["main.py"])
        self.assertEqual(evidence["deleted_files"], ["old.py"])
        self.assertEqual(evidence["function_changes"][0]["added_functions"], ["helper"])
        self.assertEqual(evidence["function_changes"][0]["modified_functions"], ["run"])
        self.assertEqual(finding["severity"], "info")
        self.assertEqual(evidence["action_taken"], "snapshot_only_no_code_changed_no_deployment")

    def test_no_duplicate_snapshot_when_commit_and_manifest_are_unchanged(self):
        manifest = {"main.py": "blob-a"}
        previous = {"commit_sha": "commit-a", "file_manifest": {"files": manifest, "functions": {"main.py": {"run": "fn-a"}}}}
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="owner/repo", source_github_ref="main",
            source_github_python_paths="main.py", source_github_token=""
        )), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-a", manifest)), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=previous), \
             patch.object(code_monitor, "save_code_snapshot") as save:
            self.assertIsNone(code_monitor.check_source_changes())
        save.assert_not_called()

    def test_hashes_python_function_bodies_with_qualified_names(self):
        class Response:
            text = """
def top_level(x):
    return x + 1

class Worker:
    def run(self):
        def nested():
            return 3
        return nested()
"""
            def raise_for_status(self):
                return None

        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_token=""
        )), patch.object(code_monitor.requests, "get", return_value=Response()):
            hashes = code_monitor.fetch_function_hashes("owner/repo", "commit-sha", "main.py")
        self.assertIn("top_level", hashes)
        self.assertIn("Worker.run", hashes)
        self.assertIn("Worker.run.nested", hashes)
        self.assertEqual(len(hashes["top_level"]), 64)

    def test_rejects_invalid_repository_identifier(self):
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="../bad/repo", source_github_ref="main",
            source_github_python_paths="main.py", source_github_token=""
        )):
            with self.assertRaises(ValueError):
                code_monitor.check_source_changes()


    def test_repository_manifest_fails_closed_when_github_tree_is_truncated(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload
            def raise_for_status(self):
                return None
            def json(self):
                return self.payload

        responses = [
            Response({"sha": "commit-a", "commit": {"tree": {"sha": "tree-a"}}}),
            Response({"truncated": True, "tree": [{"type": "blob", "path": "main.py", "sha": "blob-a"}]}),
        ]
        with patch.object(code_monitor.requests, "get", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "truncated"):
                code_monitor.fetch_repository_manifest("owner/repo", "main")

    def test_repository_manifest_rejects_empty_tree(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload
            def raise_for_status(self):
                return None
            def json(self):
                return self.payload

        responses = [
            Response({"sha": "commit-a", "commit": {"tree": {"sha": "tree-a"}}}),
            Response({"truncated": False, "tree": []}),
        ]
        with patch.object(code_monitor.requests, "get", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "empty source manifest"):
                code_monitor.fetch_repository_manifest("owner/repo", "main")

    def test_rejects_parent_traversal_source_path(self):
        with self.assertRaisesRegex(ValueError, "normalized repository-relative"):
            code_monitor.fetch_source_file("owner/repo", "commit-sha", "../secrets.py")


    def test_rejects_non_normalized_repository_paths(self):
        invalid_paths = ("/main.py", "./main.py", "src//main.py",
                         "src/../main.py", r"src\\main.py", "src/\x00main.py")
        for path in invalid_paths:
            with self.subTest(path=repr(path)):
                with self.assertRaisesRegex(ValueError, "normalized repository-relative"):
                    code_monitor.fetch_source_file("owner/repo", "commit-sha", path)

    def test_invalid_changed_python_file_does_not_advance_snapshot(self):
        previous = {
            "commit_sha": "commit-old",
            "file_manifest": {"files": {"main.py": "blob-old"},
                              "functions": {"main.py": {"run": "fn-old"}}},
        }
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="owner/repo", source_github_ref="main",
            source_github_python_paths="main.py", source_github_token=""
        )), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-new", {"main.py": "blob-new"})), \
             patch.object(code_monitor, "fetch_function_hashes",
                          side_effect=SyntaxError("invalid Python source")), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=previous), \
             patch.object(code_monitor, "save_code_snapshot") as save:
            with self.assertRaises(SyntaxError):
                code_monitor.check_source_changes()
        save.assert_not_called()


    def test_missing_function_baseline_is_backfilled_without_new_commit(self):
        manifest = {"main.py": "blob-a"}
        previous = {"commit_sha": "commit-a",
                    "file_manifest": {"files": manifest, "functions": {}}}
        hashes = {"run": "fn-a"}
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="owner/repo", source_github_ref="main",
            source_github_python_paths="main.py", source_github_token=""
        )), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-a", manifest)), \
             patch.object(code_monitor, "fetch_function_hashes", return_value=hashes), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=previous), \
             patch.object(code_monitor, "save_code_snapshot") as save:
            self.assertIsNone(code_monitor.check_source_changes())
        save.assert_called_once_with(
            "owner/repo", "main", "commit-a",
            {"files": manifest, "functions": {"main.py": hashes}},
        )


if __name__ == "__main__":
    unittest.main()
