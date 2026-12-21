import unittest
from unittest.mock import patch

from guardian import issue_commands
from guardian.improvement_advisor import build_improvement_proposal


PROPOSAL = "guardian-proposal-" + "b" * 12


class ImprovementAdvisorTests(unittest.TestCase):
    def test_low_sample_does_not_generate_strategy_proposal(self):
        proposal = build_improvement_proposal(
            {"component": "strategy.performance", "symptom": "low_recent_win_rate",
             "evidence": {"verified_decisive_outcomes": 6}},
            "guardian-" + "a" * 24,
        )
        self.assertIsNone(proposal)

    def test_proposal_is_evidence_bound_and_requires_isolated_testing(self):
        proposal = build_improvement_proposal(
            {"component": "strategy.performance", "symptom": "low_recent_win_rate",
             "severity": "warning",
             "evidence": {"verified_decisive_outcomes": 20, "win_rate_percent": 35}},
            "guardian-" + "a" * 24,
        )
        self.assertEqual(proposal["status"], "draft")
        self.assertTrue(proposal["safety"]["approval_required_before_testing"])
        self.assertTrue(proposal["safety"]["testing_approval_is_not_live_release_approval"])
        self.assertFalse(proposal["safety"]["live_code_modified"])

    def test_trace_coverage_component_generates_coverage_proposal(self):
        proposal = build_improvement_proposal(
            {"component": "trace_coverage", "symptom": "coverage_gap",
             "severity": "warning", "evidence": {"untraced_functions": ["calc_x"]}},
            "guardian-" + "a" * 24,
        )
        self.assertIsNotNone(proposal)
        self.assertIn("trace", proposal["title"].lower())

    def test_approve_test_command_is_not_live_release_approval(self):
        proposal = {"proposal_id": PROPOSAL, "status": "draft"}
        with patch.object(issue_commands, "get_improvement_proposal", return_value=proposal), \
             patch.object(issue_commands, "update_improvement_proposal_status") as update:
            reply = issue_commands._reply_for_command(f"/approve-test {PROPOSAL}")
        update.assert_called_once_with(PROPOSAL, "approved_for_testing", None)
        self.assertIn("Live Code/Strategy", reply)

    def test_reject_proposal_command(self):
        with patch.object(issue_commands, "get_improvement_proposal",
                          return_value={"proposal_id": PROPOSAL}), \
             patch.object(issue_commands, "update_improvement_proposal_status") as update:
            reply = issue_commands._reply_for_command(f"/reject-proposal {PROPOSAL} not convinced")
        update.assert_called_once_with(PROPOSAL, "rejected", "not convinced")
        self.assertIn("rejected", reply)


if __name__ == "__main__":
    unittest.main()
