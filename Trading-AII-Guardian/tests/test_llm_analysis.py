import os
import unittest
from unittest.mock import patch

from guardian.llm_analysis import analyze_issue_with_llm


class LLMAnalysisTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
