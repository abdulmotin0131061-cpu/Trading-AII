import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from guardian import backtest
from guardian.backtest import FEATURE_NAMES, run_walk_forward, run_source_walk_forward


def row(i, result):
    return {
        "start_time": (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i)).isoformat(),
        "result": result,
        "features": {name: (1.0 if result == "WIN" else -1.0) for name in FEATURE_NAMES},
    }


class WalkForwardTests(unittest.TestCase):
    def test_chronological_out_of_sample_folds_are_generated(self):
        records = [row(i, "WIN" if i % 2 == 0 else "LOSS") for i in range(100)]
        report = run_walk_forward(records, min_train=30, test_window=10, max_folds=4)
        self.assertEqual(report["status"], "COMPLETED_OUT_OF_SAMPLE_EVALUATION")
        self.assertEqual(report["fold_count"], 4)
        self.assertTrue(report["leakage_controls"]["train_precedes_test"])
        for fold in report["folds"]:
            self.assertLess(fold["train_end"], fold["test_start"])

    def test_source_validation_is_read_only_and_persists_report(self):
        records = [row(i, "WIN" if i % 2 == 0 else "LOSS") for i in range(80)]
        with patch.object(backtest, "settings", SimpleNamespace(audit_database_url="guardian-db")), \
             patch.object(backtest, "fetch_readonly_training_records", return_value=records) as fetch, \
             patch.object(backtest, "save_validation_run") as save:
            report = run_source_walk_forward("eur/usd", "buy", "1min", min_train=30, test_window=10)
        fetch.assert_called_once_with("EUR/USD", "BUY", "1min", 5000)
        save.assert_called_once()
        self.assertEqual(report["source"], "read_only_completed_trade_history")
        self.assertEqual(report["persistence_status"], "SAVED_TO_GUARDIAN_DATABASE")
        self.assertEqual(report["symbol"], "EUR/USD")

    def test_source_validation_rejects_unsafe_symbol_before_database_access(self):
        with patch.object(backtest, "fetch_readonly_training_records") as fetch:
            with self.assertRaises(ValueError):
                run_source_walk_forward("EUR/USD;DROP TABLE trades", "BUY", "1min")
        fetch.assert_not_called()

    def test_insufficient_data_does_not_create_a_result(self):
        report = run_walk_forward([row(i, "WIN") for i in range(10)], min_train=20)
        self.assertEqual(report["status"], "INSUFFICIENT_DATA")

    def test_rejects_invalid_feature_rows_and_reports_count(self):
        records = [row(i, "WIN" if i % 2 == 0 else "LOSS") for i in range(80)]
        records.append({"start_time": "bad", "result": "WIN", "features": {}})
        report = run_walk_forward(records, min_train=30, test_window=10, max_folds=2)
        self.assertEqual(report["rejected_rows"], 1)
        self.assertEqual(report["status"], "COMPLETED_OUT_OF_SAMPLE_EVALUATION")

    def test_timezone_offsets_are_normalized_before_chronological_sort(self):
        records = [row(i, "WIN" if i % 2 == 0 else "LOSS") for i in range(60)]
        # The same instants expressed with different offsets must sort by UTC,
        # not by their raw ISO-8601 string representation.
        records[0]["start_time"] = "2026-01-01T01:00:00+02:00"
        records[1]["start_time"] = "2025-12-31T23:30:00+00:00"
        report = run_walk_forward(records, min_train=30, test_window=10, max_folds=2)
        self.assertEqual(report["status"], "COMPLETED_OUT_OF_SAMPLE_EVALUATION")
        self.assertEqual(report["folds"][0]["train_start"], "2025-12-31T23:00:00+00:00")

    def test_identical_timestamps_are_never_split_across_train_and_test(self):
        records = [row(i, "WIN" if i % 2 == 0 else "LOSS") for i in range(90)]
        shared = records[29]["start_time"]
        records[30]["start_time"] = shared
        report = run_walk_forward(records, min_train=30, test_window=10, max_folds=3)
        self.assertEqual(report["status"], "COMPLETED_OUT_OF_SAMPLE_EVALUATION")
        self.assertTrue(report["leakage_controls"]["identical_timestamps_kept_in_same_fold"])
        for fold in report["folds"]:
            self.assertLess(fold["train_end"], fold["test_start"])

    def test_invalid_hyperparameters_are_rejected_even_for_small_dataset(self):
        with self.assertRaises(ValueError):
            run_walk_forward([row(0, "WIN")], min_train=5)
        with self.assertRaises(ValueError):
            run_walk_forward([row(i, "WIN" if i % 2 else "LOSS") for i in range(60)],
                             min_train=30, learning_rate=0)
        with self.assertRaises(ValueError):
            run_walk_forward([row(i, "WIN" if i % 2 else "LOSS") for i in range(60)],
                             min_train=30, l2=-0.1)

    def test_training_only_class_diversity_is_required(self):
        records = [row(i, "WIN") for i in range(80)]
        report = run_walk_forward(records, min_train=30, test_window=10, max_folds=2)
        self.assertEqual(report["status"], "INSUFFICIENT_CLASS_DIVERSITY")


if __name__ == "__main__":
    unittest.main()
