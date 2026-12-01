import unittest

from guardian.source_audit import audit_source


class SourceAuditTests(unittest.TestCase):
    def test_boundary_trace_is_not_called_full_capture(self):
        source = """
def indicator_rsi(values):
    intermediate = sum(values)
    return intermediate

def calculate_indicators(values):
    result = indicator_rsi(values)
    record_stage(trace_id='x', component='indicator.rsi', outputs={'rsi': result})
    return result
"""
        report = audit_source(source)
        rsi = next(x for x in report["functions"] if x["function"] == "indicator_rsi")
        self.assertEqual(rsi["trace_level"], "NOT_INSTRUMENTED")
        self.assertFalse(rsi["intermediate_formula_capture"])
        self.assertEqual(report["counts"]["full_intermediate_capture"], 0)

    def test_direct_trace_is_only_boundary_level(self):
        source = """
def _fit_logistic_regression(x, y):
    record_stage(trace_id='x', component='ml', outputs={'ok': True})
    return 1
"""
        report = audit_source(source)
        item = report["functions"][0]
        self.assertEqual(item["trace_level"], "BOUNDARY_ONLY")
        self.assertFalse(item["intermediate_formula_capture"])


if __name__ == "__main__":
    unittest.main()
