import unittest
from types import SimpleNamespace
from unittest.mock import patch

from guardian import code_monitor


class CodeMonitorTests(unittest.TestCase):
    def test_first_complete_snapshot_is_baseline_without_alert(self):
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="owner/repo", source_github_ref="main"
        )), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-a", {"main.py": "blob-a"})), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=None), \
             patch.object(code_monitor, "save_code_snapshot") as save:
            self.assertIsNone(code_monitor.check_source_changes())
        save.assert_called_once_with("owner/repo", "main", "commit-a", {"main.py": "blob-a"})

    def test_detects_added_modified_and_deleted_files(self):
        previous = {
            "commit_sha": "commit-old",
            "file_manifest": {"main.py": "old-main", "old.py": "old-file"},
        }
        current = {"main.py": "new-main", "new.py": "new-file"}
        with patch.object(code_monitor.settings, "source_github_repo", "owner/repo"), \
             patch.object(code_monitor.settings, "source_github_ref", "main"), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-new", current)), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=previous), \
             patch.object(code_monitor, "save_code_snapshot"):
            finding = code_monitor.check_source_changes()
        evidence = finding["evidence"]
        self.assertEqual(evidence["added_files"], ["new.py"])
        self.assertEqual(evidence["modified_files"], ["main.py"])
        self.assertEqual(evidence["deleted_files"], ["old.py"])
        self.assertEqual(finding["severity"], "info")
        self.assertEqual(evidence["action_taken"], "snapshot_only_no_code_changed_no_deployment")

    def test_no_duplicate_snapshot_when_commit_and_manifest_are_unchanged(self):
        manifest = {"main.py": "blob-a"}
        previous = {"commit_sha": "commit-a", "file_manifest": manifest}
        with patch.object(code_monitor.settings, "source_github_repo", "owner/repo"), \
             patch.object(code_monitor.settings, "source_github_ref", "main"), \
             patch.object(code_monitor, "fetch_repository_manifest",
                          return_value=("commit-a", manifest)), \
             patch.object(code_monitor, "latest_code_snapshot", return_value=previous), \
             patch.object(code_monitor, "save_code_snapshot") as save:
            self.assertIsNone(code_monitor.check_source_changes())
        save.assert_not_called()

    def test_rejects_invalid_repository_identifier(self):
        with patch.object(code_monitor, "settings", SimpleNamespace(
            source_github_repo="../bad/repo", source_github_ref="main"
        )):
            with self.assertRaises(ValueError):
                code_monitor.check_source_changes()


if __name__ == "__main__":
    unittest.main()
