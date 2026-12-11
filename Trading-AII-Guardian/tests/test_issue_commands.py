import unittest
from unittest.mock import patch

from guardian import issue_commands
from guardian.issue_tracker import (has_new_evidence_since_user_action,
                                    should_time_escalate_ignored_issue)
from guardian import runner


ISSUE = "guardian-" + "a" * 24


class IssueCommandTests(unittest.TestCase):
    def test_run_validation_uses_approved_pinned_sandbox(self):
        proposal = {
            "proposal_id": "guardian-proposal-123456abcdef",
            "issue_id": ISSUE,
            "status": "approved_for_testing",
        }
        report = {
            "status": "COMPLETED_OUT_OF_SAMPLE_EVALUATION",
            "symbol": "EUR/USD", "side": "BUY", "timeframe": "1min",
            "usable_samples": 100, "fold_count": 3,
            "pooled_out_of_sample_metrics": {"accuracy_percent": 61.0},
            "reproducible": True, "sandbox_status": "REPRODUCIBLE_FOR_HUMAN_REVIEW",
            "source_version": {"commit_sha": "c" * 40},
            "dataset_sha256": "d" * 64, "proposal_sha256": "p" * 64,
            "replay_sha256": "r" * 64,
            "persistence_status": "SAVED_TO_GUARDIAN_DATABASE",
        }
        with patch.object(issue_commands, "get_improvement_proposal", return_value=proposal), \
             patch.object(issue_commands, "update_improvement_proposal_status") as update, \
             patch.object(issue_commands, "run_proposal_sandbox", return_value=report) as run, \
             patch.object(issue_commands, "_record_memory_safely") as memory:
            reply = issue_commands._reply_for_command(
                "/run-validation guardian-proposal-123456abcdef EUR/USD BUY 1min"
            )
        run.assert_called_once_with(proposal, "EUR/USD", "BUY", "1min")
        update.assert_called_once()
        self.assertIn("REPRODUCIBLE_FOR_HUMAN_REVIEW", reply)
        self.assertIn("Source commit:", reply)
        memory.assert_called_once()

    def test_run_validation_refuses_unapproved_proposal(self):
        proposal = {"proposal_id": "guardian-proposal-123456abcdef", "status": "draft"}
        with patch.object(issue_commands, "get_improvement_proposal", return_value=proposal), \
             patch.object(issue_commands, "run_proposal_sandbox") as run:
            reply = issue_commands._reply_for_command(
                "/run-validation guardian-proposal-123456abcdef EUR/USD BUY 1min"
            )
        run.assert_not_called()
        self.assertIn("শুধু approved_for_testing", reply)


    def test_paper_command_reports_read_only_ledger_metrics(self):
        report = {
            "total": 12, "matched_total": 12, "wins": 7, "losses": 4, "draws": 1,
            "win_rate_percent": 63.64, "average_gross_return_percent": 0.12,
            "result_price_mismatches": 0,
            "breakdown": [{"symbol": "EUR/USD", "timeframe": "1min", "matched_total": 12, "win_rate_percent": 63.64}],
        }
        with patch.object(issue_commands, "paper_summary", return_value=report) as summary:
            reply = issue_commands._reply_for_command("/paper 14")
        summary.assert_called_once_with(14)
        self.assertIn("WIN 7", reply)
        self.assertIn("63.64%", reply)
        self.assertIn("EUR/USD 1min", reply)
        self.assertIn("কোনো broker order", reply)

    def test_paper_command_rejects_invalid_days(self):
        with patch.object(issue_commands, "paper_summary") as summary:
            reply = issue_commands._reply_for_command("/paper 500")
        summary.assert_not_called()
        self.assertIn("1 থেকে 365", reply)


    def test_validate_command_runs_read_only_walk_forward_and_reports_limits(self):
        report = {
            "status": "COMPLETED_OUT_OF_SAMPLE_EVALUATION",
            "symbol": "EUR/USD", "side": "BUY", "timeframe": "1min",
            "usable_samples": 100, "rejected_rows": 2, "fold_count": 3,
            "pooled_out_of_sample_metrics": {
                "accuracy_percent": 61.0, "majority_baseline_accuracy_percent": 54.0,
                "brier_score": 0.22, "log_loss": 0.61,
            },
            "persistence_status": "SAVED_TO_GUARDIAN_DATABASE",
        }
        with patch.object(issue_commands, "run_source_walk_forward", return_value=report) as run:
            reply = issue_commands._reply_for_command("/validate EUR/USD BUY 1min")
        run.assert_called_once_with("EUR/USD", "BUY", "1min")
        self.assertIn("OOS accuracy: 61.0%", reply)
        self.assertIn("Majority baseline: 54.0%", reply)
        self.assertIn("full strategy backtest নয়", reply)

    def test_validate_command_requires_symbol_side_and_timeframe(self):
        with patch.object(issue_commands, "run_source_walk_forward") as run:
            reply = issue_commands._reply_for_command("/validate EUR/USD BUY")
        run.assert_not_called()
        self.assertIn("ব্যবহার:", reply)

    def test_validate_command_hides_database_exception_details(self):
        with patch.object(issue_commands, "run_source_walk_forward",
                          side_effect=RuntimeError("private connection URL")):
            reply = issue_commands._reply_for_command("/validate EUR/USD BUY 1min")
        self.assertIn("RuntimeError", reply)
        self.assertNotIn("private connection URL", reply)

    def test_purpose_command_summarizes_runtime_inventory(self):
        stored = {
            "source_path": "main.py", "commit_sha": "1234567890abcdef",
            "inventory": {
                "function_count": 2, "dependency_edge_count": 1,
                "functions": [
                    {"qualified_name": "get_prices", "function": "get_prices",
                     "purpose_category": "data_access", "runtime_observation": "OBSERVED"},
                    {"qualified_name": "indicator_rsi", "function": "indicator_rsi",
                     "purpose_category": "indicator_calculation", "runtime_observation": "NOT_SEEN_IN_WINDOW"},
                ],
            },
        }
        with patch.object(issue_commands, "recent_purpose_inventories", return_value=[stored]):
            reply = issue_commands._reply_for_command("/purpose")
        self.assertIn("Functions: 2", reply)
        self.assertIn("Runtime observed: 1", reply)
        self.assertIn("get_prices", reply)

    def test_purpose_command_returns_specific_function_details(self):
        stored = {
            "source_path": "main.py", "commit_sha": "1234567890abcdef",
            "inventory": {
                "functions": [{
                    "qualified_name": "indicator_rsi", "function": "indicator_rsi",
                    "purpose_summary": "Calculate RSI from candle closes",
                    "purpose_category": "indicator_calculation",
                    "purpose_confidence": "NAME_HEURISTIC",
                    "runtime_observation": "OBSERVED",
                    "runtime_event_count_in_supplied_window": 42,
                    "static_callers": 1, "calls": ["_wilder_rsi_series"],
                }],
            },
        }
        with patch.object(issue_commands, "recent_purpose_inventories", return_value=[stored]):
            reply = issue_commands._reply_for_command("/purpose indicator_rsi")
        self.assertIn("Calculate RSI", reply)
        self.assertIn("Events: 42", reply)
        self.assertIn("_wilder_rsi_series", reply)

    def test_health_command_summarizes_checks_without_claiming_profitability(self):
        report = {
            "status": "degraded",
            "checks": {
                "audit_database": {"status": "ok"},
                "trace_writer": {"status": "warning", "queue_size": 1900, "queue_capacity": 2000},
            },
        }
        with patch.object(issue_commands, "check_health", return_value=report):
            reply = issue_commands._reply_for_command("/health")
        self.assertIn("Guardian Health: DEGRADED", reply)
        self.assertIn("trace_writer: WARNING", reply)
        self.assertIn("queue_size=1900", reply)
        self.assertIn("not proof of successful trading", reply)

    def test_acknowledgement_suppresses_ordinary_repeats(self):
        issue = {"issue_id": ISSUE, "title": "Test issue"}
        with patch.object(issue_commands, "get_issue", return_value=issue), \
             patch.object(issue_commands, "update_issue_status") as status:
            reply = issue_commands._reply_for_command(f"/ack {ISSUE} reviewed")
        status.assert_called_once_with(ISSUE, "acknowledged", "reviewed")
        self.assertIn("acknowledged", reply)

    def test_fixed_is_not_claimed_as_independently_verified(self):
        with patch.object(issue_commands, "get_issue", return_value={"issue_id": ISSUE}), \
             patch.object(issue_commands, "update_issue_status") as status:
            reply = issue_commands._reply_for_command(f"/fixed {ISSUE} patched")
        status.assert_called_once_with(ISSUE, "user_reported_fixed", "patched")
        self.assertIn("এখনো স্বাধীনভাবে Test", reply)

    def test_newer_evidence_after_acknowledgement_can_be_escalated(self):
        issue = {
            "evidence": {"latest_event_at": "2026-12-01T05:00:00+00:00"},
            "user_decisions": [{"at": "2026-12-01T04:00:00+00:00", "status": "acknowledged"}],
        }
        self.assertTrue(has_new_evidence_since_user_action(issue))

    def test_old_evidence_after_acknowledgement_stays_quiet(self):
        issue = {
            "evidence": {"latest_event_at": "2026-12-01T03:00:00+00:00"},
            "user_decisions": [{"at": "2026-12-01T04:00:00+00:00", "status": "ignored"}],
        }
        self.assertFalse(has_new_evidence_since_user_action(issue))

    def test_mode_command_shows_safe_default_observer_mode(self):
        with patch.object(issue_commands, "get_runtime_state", return_value="observer"):
            reply = issue_commands._reply_for_command("/mode")
        self.assertIn("Guardian mode: observer", reply)
        self.assertIn("No mode can edit live code", reply)

    def test_mode_command_persists_valid_mode(self):
        with (
            patch.object(issue_commands, "get_runtime_state", return_value="observer"),
            patch.object(issue_commands, "set_runtime_state") as save,
        ):
            reply = issue_commands._reply_for_command("/mode improvement")
        save.assert_called_once_with("guardian_mode", "improvement")
        self.assertIn("improvement", reply)

    def test_mode_command_rejects_unknown_mode(self):
        with patch.object(issue_commands, "get_runtime_state", return_value="observer"), \
             patch.object(issue_commands, "set_runtime_state") as save:
            reply = issue_commands._reply_for_command("/mode auto-trade")
        save.assert_not_called()
        self.assertIn("Mode সঠিক নয়", reply)

    def test_successful_repeat_alert_advances_evidence_baseline(self):
        with patch.object(runner, "record_issue_system_escalation") as save:
            runner._advance_escalation_baseline(ISSUE, "acknowledged", True)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], ISSUE)

    def test_failed_or_unacknowledged_alert_does_not_advance_baseline(self):
        with patch.object(runner, "record_issue_system_escalation") as save:
            runner._advance_escalation_baseline(ISSUE, "ignored", False)
            runner._advance_escalation_baseline(ISSUE, "open", True)
        save.assert_not_called()

    def test_run_validation_requires_explicit_prior_approval(self):
        proposal_id = "guardian-proposal-" + "b" * 12
        proposal = {"proposal_id": proposal_id, "status": "draft"}
        with patch.object(issue_commands, "get_improvement_proposal", return_value=proposal), \
             patch.object(issue_commands, "run_source_walk_forward") as run:
            reply = issue_commands._reply_for_command(
                f"/run-validation {proposal_id} EUR/USD BUY 1min"
            )
        run.assert_not_called()
        self.assertIn("শুধু approved_for_testing", reply)

    def test_run_validation_requires_all_market_arguments(self):
        with patch.object(issue_commands, "run_source_walk_forward") as run:
            reply = issue_commands._reply_for_command(
                "/run-validation guardian-proposal-" + "b" * 12 + " EUR/USD BUY"
            )
        run.assert_not_called()
        self.assertIn("ব্যবহার:", reply)

    def test_run_validation_moves_approved_proposal_to_testing_and_runs_read_only(self):
        proposal_id = "guardian-proposal-" + "b" * 12
        proposal = {"proposal_id": proposal_id, "status": "approved_for_testing"}
        report = {
            "status": "COMPLETED_OUT_OF_SAMPLE_EVALUATION", "symbol": "EUR/USD",
            "side": "BUY", "timeframe": "1min", "usable_samples": 120, "fold_count": 4,
            "pooled_out_of_sample_metrics": {"accuracy_percent": 60.0,
                "majority_baseline_accuracy_percent": 52.0, "brier_score": 0.2, "log_loss": 0.6},
            "persistence_status": "SAVED_TO_GUARDIAN_DATABASE",
            "reproducible": True, "sandbox_status": "REPRODUCIBLE_FOR_HUMAN_REVIEW",
            "source_version": {"commit_sha": "c" * 40},
            "dataset_sha256": "d" * 64, "proposal_sha256": "p" * 64,
            "replay_sha256": "r" * 64,
        }
        with patch.object(issue_commands, "get_improvement_proposal", return_value=proposal), \
             patch.object(issue_commands, "update_improvement_proposal_status") as status, \
             patch.object(issue_commands, "run_proposal_sandbox", return_value=report) as run:
            reply = issue_commands._reply_for_command(
                f"/run-validation {proposal_id} EUR/USD BUY 1min"
            )
        status.assert_called_once_with(proposal_id, "testing",
            "User-approved pinned reproducibility sandbox started for EUR/USD BUY 1min")
        run.assert_called_once_with(proposal, "EUR/USD", "BUY", "1min")
        self.assertIn("Proposal remains in testing", reply)
        self.assertIn("full strategy backtest নয়", reply)

    def test_successful_run_validation_records_metrics_in_audit_memory(self):
        proposal_id = "guardian-proposal-" + "c" * 12
        proposal = {"proposal_id": proposal_id, "status": "approved_for_testing",
                    "issue_id": ISSUE}
        report = {
            "status": "COMPLETED_OUT_OF_SAMPLE_EVALUATION", "symbol": "EUR/USD",
            "side": "BUY", "timeframe": "1min", "usable_samples": 80, "fold_count": 3,
            "pooled_out_of_sample_metrics": {"accuracy_percent": 59.0,
                "majority_baseline_accuracy_percent": 51.0, "brier_score": 0.24, "log_loss": 0.63},
            "persistence_status": "SAVED_TO_GUARDIAN_DATABASE",
            "reproducible": True, "sandbox_status": "REPRODUCIBLE_FOR_HUMAN_REVIEW",
            "source_version": {"commit_sha": "c" * 40},
            "dataset_sha256": "d" * 64, "proposal_sha256": "p" * 64,
            "replay_sha256": "r" * 64,
        }
        with (
            patch.object(issue_commands, "get_improvement_proposal", return_value=proposal),
            patch.object(issue_commands, "update_improvement_proposal_status"),
            patch.object(issue_commands, "run_proposal_sandbox", return_value=report),
            patch.object(issue_commands, "record_memory_event") as save,
        ):
            issue_commands._reply_for_command(
                f"/run-validation {proposal_id} EUR/USD BUY 1min"
            )
        self.assertEqual(save.call_args.kwargs["event_kind"], "validation_result")
        self.assertEqual(save.call_args.kwargs["metadata"]["sample_count"], 80)
        self.assertEqual(save.call_args.kwargs["metadata"]["accuracy_percent"], 59.0)

    def test_run_validation_marks_failed_if_read_only_validation_errors(self):
        proposal_id = "guardian-proposal-" + "b" * 12
        proposal = {"proposal_id": proposal_id, "status": "approved_for_testing",
                    "issue_id": ISSUE}
        with (
            patch.object(issue_commands, "get_improvement_proposal", return_value=proposal),
            patch.object(issue_commands, "update_improvement_proposal_status") as status,
            patch.object(issue_commands, "run_proposal_sandbox",
                         side_effect=RuntimeError("private database url")),
            patch.object(issue_commands, "record_memory_event") as save,
        ):
            reply = issue_commands._reply_for_command(
                f"/run-validation {proposal_id} EUR/USD BUY 1min"
            )
        self.assertEqual(status.call_count, 2)
        self.assertEqual(status.call_args.args[:2], (proposal_id, "failed"))
        self.assertIn("RuntimeError", reply)
        self.assertNotIn("private database url", reply)
        self.assertEqual(save.call_args.kwargs["event_kind"], "validation_result")
        self.assertEqual(save.call_args.kwargs["metadata"]["validation_status"], "failed")

    def test_invalid_issue_id_is_rejected(self):
        reply = issue_commands._reply_for_command("/ack guardian-not-an-id")
        self.assertIn("সঠিক নয়", reply)

    def test_only_configured_chat_can_change_issue_status(self):
        updates = [{
            "update_id": 17,
            "message": {"chat": {"id": 123}, "text": f"/ack {ISSUE}"},
        }]
        with patch.object(issue_commands, "configured_chat_id", return_value="999"), \
             patch.object(issue_commands, "get_runtime_state", return_value="0"), \
             patch.object(issue_commands, "poll_telegram_updates", return_value=updates), \
             patch.object(issue_commands, "set_runtime_state") as save, \
             patch.object(issue_commands, "update_issue_status") as status:
            issue_commands.process_telegram_commands()
        status.assert_not_called()
        save.assert_called_once_with("telegram_update_offset", "18")

    def test_ignored_issue_escalates_after_24_hours_when_still_observed(self):
        from datetime import datetime, timezone
        issue = {"status": "ignored", "user_decisions": [
            {"at": "2026-12-01T04:00:00+00:00", "status": "ignored"}]}
        now = datetime(2026, 12, 2, 4, 0, tzinfo=timezone.utc)
        self.assertTrue(should_time_escalate_ignored_issue(issue, now=now))

    def test_ignored_issue_does_not_escalate_before_24_hours(self):
        from datetime import datetime, timezone
        issue = {"status": "ignored", "user_decisions": [
            {"at": "2026-12-01T04:00:00+00:00", "status": "ignored"}]}
        now = datetime(2026, 12, 2, 3, 59, tzinfo=timezone.utc)
        self.assertFalse(should_time_escalate_ignored_issue(issue, now=now))

    def test_acknowledged_issue_is_not_time_escalated(self):
        from datetime import datetime, timezone
        issue = {"status": "acknowledged", "user_decisions": [
            {"at": "2026-12-01T04:00:00+00:00", "status": "acknowledged"}]}
        now = datetime(2026, 12, 5, 4, 0, tzinfo=timezone.utc)
        self.assertFalse(should_time_escalate_ignored_issue(issue, now=now))

    def test_system_escalation_restarts_the_24_hour_quiet_period(self):
        from datetime import datetime, timezone
        issue = {"status": "ignored", "user_decisions": [
            {"at": "2026-12-01T04:00:00+00:00", "status": "ignored"},
            {"at": "2026-12-02T04:00:00+00:00", "status": "system_escalated"}]}
        now = datetime(2026, 12, 3, 3, 59, tzinfo=timezone.utc)
        self.assertFalse(should_time_escalate_ignored_issue(issue, now=now))
        now = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        self.assertTrue(should_time_escalate_ignored_issue(issue, now=now))


if __name__ == "__main__":
    unittest.main()
