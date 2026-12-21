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

    def test_module_and_function_purpose_summaries_include_docstring_evidence(self):
        report = build_purpose_map('''
"""Signal engine that calculates indicators and produces directional signals."""
import math
from collections import Counter

def get_prices():
    """Fetch recent market prices from the configured provider."""
    return []
''')
        item = report["functions"][0]
        self.assertIn("Signal engine", report["module_purpose_summary"])
        self.assertIn("math", report["imports"])
        self.assertEqual(report["top_level_function_count"], 1)
        self.assertEqual(item["purpose_summary_source"], "DOCSTRING")
        self.assertIn("Fetch recent market prices", item["purpose_summary"])

    def test_qualified_names_preserve_duplicate_class_methods_and_report_ambiguity(self):
        source = '''
def same_name():
    return 1

class First:
    def same_name(self):
        return same_name()

class Second:
    def same_name(self):
        return 2

def caller():
    return same_name()
'''
        report = build_purpose_map(source, runtime_events=[
            {"operation": "First.same_name"},
            {"operation": "module.same_name"},
        ])
        by_qualified = {x["qualified_name"]: x for x in report["functions"]}
        self.assertIn("same_name", by_qualified)
        self.assertIn("First.same_name", by_qualified)
        self.assertIn("Second.same_name", by_qualified)
        self.assertEqual(by_qualified["First.same_name"]["runtime_observation"], "OBSERVED")
        self.assertEqual(by_qualified["Second.same_name"]["runtime_observation"],
                         "AMBIGUOUS_RUNTIME_MATCH")
        self.assertGreater(report["ambiguous_call_count"], 0)
        self.assertTrue(all(x["resolution"] == "AMBIGUOUS_NOT_GUESSED"
                            for x in report["ambiguous_calls"]))

    def test_nested_function_calls_are_not_attributed_to_parent(self):
        report = build_purpose_map("""
def outer():
    def inner():
        return helper()
    return 1

def helper():
    return 2
""")
        by_name = {x["qualified_name"]: x for x in report["functions"]}
        self.assertNotIn("helper", by_name["outer"]["calls"])
        self.assertIn("helper", by_name["outer.inner"]["calls"])

    def test_runtime_absence_is_not_labelled_as_broken(self):
        report = build_purpose_map("def _unused():\n    return None\n")
        item = report["functions"][0]
        self.assertEqual(item["runtime_observation"], "NOT_SEEN_IN_WINDOW")
        self.assertEqual(item["static_reference_status"], "NO_INTERNAL_CALLER_FOUND")


if __name__ == "__main__":
    unittest.main()
