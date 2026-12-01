import unittest

from guardian.source_audit import audit_source, validate_trace_coverage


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

    def test_formula_trace_is_reported_as_partial_not_complete(self):
        source = """
def indicator_rsi(values):
    deltas = values.diff()
    record = deltas.mean()
    _guardian_formula_trace('indicator.rsi', 'delta_mean', intermediates={'deltas': deltas})
    return record
"""
        report = audit_source(source)
        item = report["functions"][0]
        self.assertEqual(item["trace_level"], "FORMULA_STEPS_PARTIAL")
        self.assertFalse(item["intermediate_formula_capture"])

    def test_trace_decorator_is_detected(self):
        source = """
@trace_function('indicator.ema')
def indicator_ema(values):
    return values[-1]
"""
        report = audit_source(source)
        self.assertEqual(report["functions"][0]["trace_level"], "BOUNDARY_ONLY")

    def test_coverage_policy_rejects_new_uninstrumented_calculations(self):
        report = audit_source("""
def indicator_new(values):
    return sum(values)
""")
        violations = validate_trace_coverage(report, fail_on_uninstrumented=True)
        self.assertEqual(len(violations), 1)
        self.assertIn("indicator_new", violations[0])

    def test_coverage_policy_allows_explicit_partial_trace_without_claiming_complete(self):
        report = audit_source("""
def indicator_new(values):
    _guardian_formula_trace('indicator.new', 'sum', intermediates={'n': len(values)})
    return sum(values)
""")
        self.assertEqual(validate_trace_coverage(report, fail_on_uninstrumented=True), [])
        self.assertEqual(report["counts"]["full_intermediate_capture"], 0)

    def test_aggregated_helpers_are_identified(self):
        source = """
def _recency_weight(age_days):
    return 0.5 ** age_days
"""
        report = audit_source(source)
        item = report["functions"][0]
        self.assertEqual(item["trace_level"], "AGGREGATED_IN_CALLER")
        self.assertEqual(item["aggregation_owner"], "_recency_weighted_statistics")


if __name__ == "__main__":
    unittest.main()
