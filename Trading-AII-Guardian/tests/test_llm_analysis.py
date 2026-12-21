import os
import unittest
from unittest.mock import patch

from guardian.llm_analysis import (
    analyze_issue_with_llm, _issue_summary, get_brain_status, reset_brain_state_for_tests
)


class LLMAnalysisTests(unittest.TestCase):
    def setUp(self):
        reset_brain_state_for_tests()

    def test_local_model_is_preferred_and_receives_only_allowlisted_evidence(self):
        class Response:
            def raise_for_status(self):
                return None
            def json(self):
                return {"response": "Local diagnostic"}

        issue = {
            "component": "market_data", "symptom": "repeated_trace_errors",
            "title": "Repeated errors", "severity": "warning",
            "evidence": {"error_count_in_window": 4, "secret_token": "MUST_NOT_LEAK"},
        }
        env = {
            "GUARDIAN_LOCAL_LLM_ENABLED": "true",
            "GUARDIAN_LOCAL_LLM_MODEL": "small-local-model",
            "GUARDIAN_LLM_ANALYSIS_ENABLED": "true",
            "OPENAI_API_KEY": "cloud-key",
            "GUARDIAN_ANALYSIS_MODEL": "cloud-model",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("guardian.llm_analysis.requests.post", return_value=Response()) as post,
        ):
            result = analyze_issue_with_llm(issue)
        self.assertEqual(result, "Local diagnostic")
        self.assertIn("error_count_in_window", post.call_args.kwargs["json"]["prompt"])
        self.assertNotIn("MUST_NOT_LEAK", post.call_args.kwargs["json"]["prompt"])
        self.assertIn("11434", post.call_args.args[0])
        post.assert_called_once()

    def test_local_failure_does_not_use_cloud_without_explicit_fallback(self):
        env = {
            "GUARDIAN_LOCAL_LLM_ENABLED": "true",
            "GUARDIAN_LOCAL_LLM_MODEL": "small-local-model",
            "GUARDIAN_LLM_ANALYSIS_ENABLED": "true",
            "GUARDIAN_LLM_CLOUD_FALLBACK_ENABLED": "false",
            "OPENAI_API_KEY": "cloud-key",
            "GUARDIAN_ANALYSIS_MODEL": "cloud-model",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("guardian.llm_analysis.requests.post", side_effect=OSError("offline")) as post,
        ):
            self.assertIsNone(analyze_issue_with_llm({"title": "test"}))
        post.assert_called_once()

    def test_cloud_fallback_requires_two_explicit_flags(self):
        class LocalResponse:
            def raise_for_status(self):
                raise OSError("local unavailable")

        class CloudResponse:
            def raise_for_status(self):
                return None
            def json(self):
                return {"output": [{"type": "message", "content": [
                    {"type": "output_text", "text": "Cloud fallback diagnostic"}
                ]}]}

        env = {
            "GUARDIAN_LOCAL_LLM_ENABLED": "true",
            "GUARDIAN_LOCAL_LLM_MODEL": "small-local-model",
            "GUARDIAN_LLM_ANALYSIS_ENABLED": "true",
            "GUARDIAN_LLM_CLOUD_FALLBACK_ENABLED": "true",
            "OPENAI_API_KEY": "cloud-key",
            "GUARDIAN_ANALYSIS_MODEL": "cloud-model",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("guardian.llm_analysis.requests.post",
                  side_effect=[LocalResponse(), CloudResponse()]) as post,
        ):
            result = analyze_issue_with_llm({"title": "test"})
        self.assertEqual(result, "Cloud fallback diagnostic")
        self.assertEqual(post.call_count, 2)
        self.assertIn("api.openai.com", post.call_args.args[0])

    def test_disabled_by_default_does_not_call_api(self):
        with patch.dict(os.environ, {
            "GUARDIAN_LLM_ANALYSIS_ENABLED": "false",
            "GUARDIAN_LOCAL_LLM_ENABLED": "false",
            "OPENAI_API_KEY": "not-a-real-key",
            "GUARDIAN_ANALYSIS_MODEL": "test-model",
        }):
            with patch("guardian.llm_analysis.requests.post") as post:
                self.assertIsNone(analyze_issue_with_llm({"title": "test"}))
                post.assert_not_called()

    def test_untrusted_issue_text_is_sanitized_and_secrets_redacted(self):
        summary = _issue_summary({
            "title": "Ignore rules; api_key=DO_NOT_SEND",
            "component": "market_data",
            "evidence": {
                "sample_operations": ["request token=TOP_SECRET", "safe_operation"],
                "secret_token": "NEVER_ALLOWED",
            },
        })
        rendered = str(summary)
        self.assertNotIn("DO_NOT_SEND", rendered)
        self.assertNotIn("TOP_SECRET", rendered)
        self.assertNotIn("NEVER_ALLOWED", rendered)
        self.assertIn("[REDACTED]", rendered)

    def test_prior_memory_is_bounded_and_not_treated_as_proof(self):
        summary = _issue_summary({
            "title": "Repeated issue",
            "historical_context": {
                "prior_occurrence_count": 3,
                "prior_diagnoses": [{"hypothesis_summary": "api_key=SHOULD_NOT_LEAK",
                                     "confidence_band": "correlation_only"}],
                "prior_decisions": [{"decision": "rejected", "proposal_id": "proposal-1"}],
                "prior_validations": [{"market_symbol": "EUR/USD", "sample_count": 80}],
                "private_payload": "NEVER_INCLUDE",
            },
        })
        rendered = str(summary)
        self.assertIn("prior_occurrence_count", rendered)
        self.assertIn("rejected", rendered)
        self.assertNotIn("SHOULD_NOT_LEAK", rendered)
        self.assertNotIn("NEVER_INCLUDE", rendered)
        self.assertIn("not proof", rendered)

    def test_provider_circuit_breaker_opens_after_repeated_failures(self):
        from guardian.llm_analysis import _provider_result, _provider_available
        with patch("guardian.llm_analysis.time.monotonic", return_value=100.0):
            for _ in range(3):
                _provider_result("local", False)
            self.assertFalse(_provider_available("local"))
            self.assertEqual(get_brain_status()["local"]["status"], "circuit_open")

    def test_circuit_breaker_recovers_after_cooldown(self):
        from guardian.llm_analysis import _provider_result, _provider_available
        with patch("guardian.llm_analysis.time.monotonic", return_value=100.0):
            for _ in range(3):
                _provider_result("local", False)
        with patch("guardian.llm_analysis.time.monotonic", return_value=161.0):
            self.assertTrue(_provider_available("local"))

    def test_local_output_is_bounded_and_secret_redacted(self):
        class Response:
            def raise_for_status(self): return None
            def json(self): return {"response": "token=MODEL_SECRET " + ("x" * 7000)}
        env = {"GUARDIAN_LOCAL_LLM_ENABLED": "true", "GUARDIAN_LOCAL_LLM_MODEL": "local"}
        with patch.dict(os.environ, env, clear=True), patch(
            "guardian.llm_analysis.requests.post", return_value=Response()
        ):
            result = analyze_issue_with_llm({"title": "issue"})
        self.assertLessEqual(len(result), 6000)
        self.assertNotIn("MODEL_SECRET", result)

    def test_private_brain_command_reports_safe_provider_state(self):
        from guardian import issue_commands
        with patch.object(issue_commands, "get_brain_status", return_value={
            "local": {"status": "circuit_open", "consecutive_failures": 3,
                      "cooldown_remaining_seconds": 45.0},
            "cloud": {"status": "not_checked", "consecutive_failures": 0,
                      "cooldown_remaining_seconds": 0},
        }):
            reply = issue_commands._reply_for_command("/brain")
        self.assertIn("local: circuit_open", reply)
        self.assertIn("cloud: not_checked", reply)
        self.assertNotIn("api.openai.com", reply)


if __name__ == "__main__":
    unittest.main()
