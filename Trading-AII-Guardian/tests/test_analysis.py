import unittest

from guardian.analysis import analyze_recent_events


class GuardianAnalysisTests(unittest.TestCase):
    def test_detects_errors_with_evidence(self):
        events = [
            {"component": "market_data", "operation": "fetch", "status": "error",
             "error": {"type": "TimeoutError"}},
            {"component": "market_data", "operation": "fetch", "status": "error",
             "error": {"type": "TimeoutError"}},
        ]
        findings = analyze_recent_events(events)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["component"], "market_data")
        self.assertEqual(findings[0]["evidence"]["error_count_in_window"], 2)

    def test_low_win_rate_requires_minimum_sample(self):
        small = [{"component": "outcome.verification", "outputs": {"result": "LOSS"}}] * 9
        self.assertFalse(any(x["component"] == "strategy.performance"
                             for x in analyze_recent_events(small)))
        enough = small + [{"component": "outcome.verification", "outputs": {"result": "WIN"}}]
        findings = analyze_recent_events(enough)
        self.assertTrue(any(x["component"] == "strategy.performance" for x in findings))


if __name__ == "__main__":
    unittest.main()
