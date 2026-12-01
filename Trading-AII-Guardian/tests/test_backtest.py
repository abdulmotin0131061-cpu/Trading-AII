import unittest
from datetime import datetime, timedelta, timezone

from guardian.backtest import FEATURE_NAMES, run_walk_forward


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

    def test_insufficient_data_does_not_create_a_result(self):
        report = run_walk_forward([row(i, "WIN") for i in range(10)], min_train=20)
        self.assertEqual(report["status"], "INSUFFICIENT_DATA")

    def test_rejects_invalid_feature_rows_and_reports_count(self):
        records = [row(i, "WIN" if i % 2 == 0 else "LOSS") for i in range(80)]
        records.append({"start_time": "bad", "result": "WIN", "features": {}})
        report = run_walk_forward(records, min_train=30, test_window=10, max_folds=2)
        self.assertEqual(report["rejected_rows"], 1)
        self.assertEqual(report["status"], "COMPLETED_OUT_OF_SAMPLE_EVALUATION")

    def test_training_only_class_diversity_is_required(self):
        records = [row(i, "WIN") for i in range(40)] + [row(i + 40, "LOSS") for i in range(10)]
        report = run_walk_forward(records, min_train=20, test_window=10, max_folds=2)
        self.assertEqual(report["status"], "COMPLETED_OUT_OF_SAMPLE_EVALUATION")


if __name__ == "__main__":
    unittest.main()
