import unittest

from guardian.shadow import canonical_dataset_fingerprint, compare_shadow_decisions


class ShadowComparisonTests(unittest.TestCase):
    def setUp(self):
        self.cases = [
            {"case_id": f"case-{i:02}", "baseline_decision": "BUY",
             "candidate_decision": "SELL" if i % 2 else "BUY",
             "market_direction": "UP" if i % 2 == 0 else "DOWN"}
            for i in range(24)
        ]

    def test_requires_approval(self):
        with self.assertRaises(PermissionError):
            compare_shadow_decisions(self.cases, proposal_id="p-1",
                                     approval_status="proposed",
                                     source_commit="a" * 40)

    def test_paired_metrics_and_fingerprint(self):
        fingerprint = canonical_dataset_fingerprint(self.cases)
        result = compare_shadow_decisions(
            self.cases, proposal_id="p-1",
            approval_status="approved_for_testing",
            source_commit="a" * 40,
            expected_dataset_fingerprint=fingerprint,
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["case_count"], 24)
        self.assertEqual(result["decision_disagreement_count"], 12)
        self.assertEqual(result["baseline"]["decisive_accuracy_percent"], 50.0)
        self.assertEqual(result["candidate"]["decisive_accuracy_percent"], 100.0)

    def test_fingerprint_is_order_independent_and_detects_change(self):
        expected = canonical_dataset_fingerprint(self.cases)
        self.assertEqual(expected, canonical_dataset_fingerprint(list(reversed(self.cases))))
        changed = [dict(row) for row in self.cases]
        changed[0]["candidate_decision"] = "SELL"
        with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
            compare_shadow_decisions(
                changed, proposal_id="p-1",
                approval_status="approved_for_testing",
                source_commit="a" * 40,
                expected_dataset_fingerprint=expected,
            )

    def test_rejects_baseline_relative_win_loss_labels(self):
        rows = [dict(self.cases[0], market_direction="WIN")]
        with self.assertRaisesRegex(ValueError, "market_direction"):
            compare_shadow_decisions(
                rows, proposal_id="p-1",
                approval_status="approved_for_testing",
                source_commit="a" * 40,
            )

    def test_no_trade_reduces_coverage_not_directional_sample(self):
        rows = [
            {"case_id": "a", "baseline_decision": "NO_TRADE",
             "candidate_decision": "BUY", "market_direction": "UP"},
            {"case_id": "b", "baseline_decision": "SELL",
             "candidate_decision": "NO_TRADE", "market_direction": "DOWN"},
        ]
        result = compare_shadow_decisions(
            rows, proposal_id="p-1", approval_status="approved_for_testing",
            source_commit="a" * 40, min_cases=1,
        )
        self.assertEqual(result["baseline"]["coverage_percent"], 50.0)
        self.assertEqual(result["candidate"]["coverage_percent"], 50.0)
        self.assertEqual(result["baseline"]["decisive_samples"], 1)
        self.assertEqual(result["candidate"]["decisive_samples"], 1)

    def test_duplicate_case_rejected(self):
        rows = self.cases + [dict(self.cases[0])]
        with self.assertRaisesRegex(ValueError, "unique"):
            compare_shadow_decisions(rows, proposal_id="p-1",
                                     approval_status="approved_for_testing",
                                     source_commit="a" * 40)

    def test_insufficient_data_does_not_claim_completion(self):
        result = compare_shadow_decisions(
            self.cases[:3], proposal_id="p-1",
            approval_status="approved_for_testing",
            source_commit="a" * 40, min_cases=20,
        )
        self.assertEqual(result["status"], "INSUFFICIENT_DATA")


if __name__ == "__main__":
    unittest.main()
