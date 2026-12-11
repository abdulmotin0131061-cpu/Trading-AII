import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from guardian import sandbox
from guardian.backtest import FEATURE_NAMES


def records():
    return [
        {
            "start_time": (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i)).isoformat(),
            "result": "WIN" if i % 2 else "LOSS",
            "features": {name: float(i % 3) for name in FEATURE_NAMES},
        }
        for i in range(80)
    ]


class ProposalSandboxTests(unittest.TestCase):
    def setUp(self):
        self.proposal = {
            "proposal_id": "guardian-proposal-123456abcdef",
            "issue_id": "guardian-" + "a" * 24,
            "title": "Test safe validation",
            "rationale": "Evidence-based",
            "proposed_action": "Validate only",
            "risk_level": "low",
            "validation_plan": ["read-only replay"],
            "status": "approved_for_testing",
        }

    def test_requires_explicit_testing_approval(self):
        self.proposal["status"] = "draft"
        with self.assertRaises(PermissionError):
            sandbox.run_proposal_sandbox(self.proposal, "EUR/USD", "BUY", "1min")

    def test_pins_source_data_proposal_and_replay_hashes(self):
        fake_report = {
            "status": "COMPLETED_OUT_OF_SAMPLE_EVALUATION",
            "usable_samples": 80, "rejected_rows": 0, "fold_count": 2,
            "folds": [], "pooled_out_of_sample_metrics": {"accuracy_percent": 60.0},
            "limitations": ["Not a full strategy backtest"],
        }
        with patch.object(sandbox, "_source_identity", return_value={
            "repository": "org/repo", "git_ref": "feature",
            "commit_sha": "c" * 40, "source_path": "main.py",
            "source_blob_sha": "b" * 40, "evaluator_sha256": "e" * 64,
        }), patch.object(sandbox.backtest, "fetch_readonly_training_records", return_value=records()), \
             patch.object(sandbox.backtest, "run_walk_forward", return_value=fake_report) as evaluate, \
             patch.object(sandbox, "settings", SimpleNamespace(audit_database_url="guardian-db")), \
             patch.object(sandbox, "save_validation_run") as save:
            result = sandbox.run_proposal_sandbox(
                self.proposal, "eur/usd", "buy", "1min", min_train=30, test_window=10
            )
        self.assertEqual(evaluate.call_count, 2)
        self.assertTrue(result["reproducible"])
        self.assertEqual(result["source_version"]["commit_sha"], "c" * 40)
        self.assertEqual(result["source_version"]["source_blob_sha"], "b" * 40)
        self.assertEqual(len(result["dataset_sha256"]), 64)
        self.assertEqual(len(result["proposal_sha256"]), 64)
        self.assertEqual(result["sandbox_status"], "REPRODUCIBLE_FOR_HUMAN_REVIEW")
        self.assertFalse(result["safety"]["broker_orders"])
        save.assert_called_once()
        self.assertEqual(result["persistence_status"], "SAVED_TO_GUARDIAN_DATABASE")

    def test_reproducible_but_insufficient_data_is_blocked(self):
        report = {
            "status": "INSUFFICIENT_DATA", "usable_samples": 20,
            "rejected_rows": 0, "fold_count": 0, "folds": [],
            "limitations": [],
        }
        with patch.object(sandbox, "_source_identity", return_value={
            "repository": "org/repo", "git_ref": "feature",
            "commit_sha": "c" * 40, "source_path": "main.py",
            "source_blob_sha": "b" * 40, "evaluator_sha256": "e" * 64,
        }), patch.object(sandbox.backtest, "fetch_readonly_training_records", return_value=records()), \
             patch.object(sandbox.backtest, "run_walk_forward", return_value=report), \
             patch.object(sandbox, "settings", SimpleNamespace(audit_database_url="")):
            result = sandbox.run_proposal_sandbox(
                self.proposal, "EUR/USD", "BUY", "1min", min_train=30, test_window=10
            )
        self.assertTrue(result["reproducible"])
        self.assertFalse(result["evaluation_complete"])
        self.assertEqual(result["sandbox_status"], "INSUFFICIENT_EVALUATION_BLOCKED")

    def test_missing_source_pin_fails_closed(self):
        with patch.object(sandbox, "settings", SimpleNamespace(source_github_repo="", source_github_ref="")):
            with self.assertRaises(RuntimeError):
                sandbox.run_proposal_sandbox(self.proposal, "EUR/USD", "BUY", "1min")


if __name__ == "__main__":
    unittest.main()
