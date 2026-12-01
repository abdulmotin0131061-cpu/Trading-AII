import unittest
from types import SimpleNamespace
from unittest.mock import patch

from guardian import purpose_monitor


SOURCE = '''
"""A simple signal module."""
def get_prices():
    return []

def indicator_rsi():
    return get_prices()
'''


class PurposeMonitorTests(unittest.TestCase):
    def _settings(self):
        return SimpleNamespace(
            source_github_repo="owner/repo",
            source_github_ref="main",
            source_github_python_paths="main.py",
        )

    def test_refresh_persists_inventory_and_runtime_observation(self):
        with patch.object(purpose_monitor, "settings", self._settings()), \
             patch.object(purpose_monitor, "fetch_repository_manifest",
                          return_value=("commit-1", {"main.py": "blob-1"})), \
             patch.object(purpose_monitor, "fetch_source_file", return_value=SOURCE), \
             patch.object(purpose_monitor, "latest_purpose_inventory", return_value=None), \
             patch.object(purpose_monitor, "save_purpose_inventory") as save:
            results = purpose_monitor.refresh_purpose_inventories(
                [{"operation": "get_prices"}]
            )
        self.assertEqual(results[0]["status"], "updated")
        self.assertEqual(results[0]["function_count"], 2)
        self.assertEqual(results[0]["runtime_observed_count"], 1)
        self.assertEqual(results[0]["runtime_observation_window_hours"], 24)
        self.assertEqual(results[0]["runtime_event_count_in_window"], 1)
        self.assertFalse(results[0]["code_version_changed"])
        save.assert_called_once()
        self.assertEqual(save.call_args.args[:4], ("owner/repo", "main", "main.py", "commit-1"))

    def test_changed_commit_reports_added_and_deleted_functions(self):
        previous = {
            "commit_sha": "commit-old",
            "inventory": {
                "functions": [
                    {"qualified_name": "old_function", "purpose_category": "other_or_unknown"}
                ]
            },
        }
        with patch.object(purpose_monitor, "settings", self._settings()), \
             patch.object(purpose_monitor, "fetch_repository_manifest",
                          return_value=("commit-new", {"main.py": "blob-new"})), \
             patch.object(purpose_monitor, "fetch_source_file", return_value=SOURCE), \
             patch.object(purpose_monitor, "latest_purpose_inventory", return_value=previous), \
             patch.object(purpose_monitor, "save_purpose_inventory"):
            results = purpose_monitor.refresh_purpose_inventories([])
        changes = results[0]["function_changes"]
        self.assertTrue(results[0]["code_version_changed"])
        self.assertEqual(changes["added"], ["get_prices", "indicator_rsi"])
        self.assertEqual(changes["deleted"], ["old_function"])

    def test_missing_source_path_is_reported_not_guessed(self):
        with patch.object(purpose_monitor, "settings", self._settings()), \
             patch.object(purpose_monitor, "fetch_repository_manifest",
                          return_value=("commit-1", {})):
            results = purpose_monitor.refresh_purpose_inventories([])
        self.assertEqual(results[0]["status"], "source_file_not_found")


if __name__ == "__main__":
    unittest.main()
