import os
import unittest
from unittest.mock import patch

from guardian.llm_analysis import analyze_issue_with_llm


class LLMAnalysisTests(unittest.TestCase):
    def test_disabled_by_default_does_not_call_api(self):
        with patch.dict(os.environ, {"GUARDIAN_LLM_ANALYSIS_ENABLED": "false",
                                     "OPENAI_API_KEY": "not-a-real-key",
                                     "GUARDIAN_ANALYSIS_MODEL": "test-model"}):
            with patch("guardian.llm_analysis.requests.post") as post:
                self.assertIsNone(analyze_issue_with_llm({"title": "test"}))
                post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
