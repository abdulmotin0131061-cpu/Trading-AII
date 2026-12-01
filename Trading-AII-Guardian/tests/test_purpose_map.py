import unittest

from guardian.purpose_map import build_purpose_map


class PurposeMapTests(unittest.TestCase):
    def test_builds_dependency_edges_and_function_purpose(self):
        source = '''
def get_prices():
    """Fetch candle data."""
    return []

def indicator_rsi(prices):
    values = get_prices()
    return values

def unused_helper():
    return 1
'''
        report = build_purpose_map(source, runtime_events=[
            {"operation": "indicator_rsi"},
        ])
        by_name = {x["function"]: x for x in report["functions"]}
        self.assertEqual(by_name["get_prices"]["purpose_category"], "data_access")
        self.assertEqual(by_name["indicator_rsi"]["purpose_category"], "indicator_calculation")
        self.assertEqual(by_name["get_prices"]["static_callers"], 1)
        self.assertEqual(by_name["indicator_rsi"]["runtime_observation"], "OBSERVED")
        self.assertEqual(by_name["unused_helper"]["runtime_observation"], "NOT_SEEN_IN_WINDOW")
        self.assertEqual(report["dependency_edge_count"], 1)
        self.assertEqual(report["semantic_certainty"], "HEURISTIC_NOT_PROOF")

    def test_runtime_absence_is_not_labelled_as_broken(self):
        report = build_purpose_map("def _unused():\n    return None\n")
        item = report["functions"][0]
        self.assertEqual(item["runtime_observation"], "NOT_SEEN_IN_WINDOW")
        self.assertEqual(item["static_reference_status"], "NO_INTERNAL_CALLER_FOUND")


if __name__ == "__main__":
    unittest.main()
