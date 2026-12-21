import ast
import unittest
from pathlib import Path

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

    def test_indicator_pipeline_labels_adx_sma_market_regime_explicitly(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(
            item for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef) and item.name == "calculate_indicators"
        )
        function_source = ast.get_source_segment(source, node)
        for required in (
            "market_regime.classification", "weak_trend_below", "strong_trend_at_or_above",
            "TRENDING_BULLISH", "TRENDING_BEARISH", "RANGING_OR_WEAK_TREND",
            "TRANSITIONAL", "UNKNOWN",
        ):
            self.assertIn(required, function_source)

    def test_outcome_trace_is_emitted_only_after_source_trade_commit(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(
            item for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef) and item.name == "check_result"
        )
        function_source = ast.get_source_segment(source, node)
        commit_gate = function_source.index("if not complete_trade_and_learn")
        outcome_event = function_source.index('component="outcome.verification"')
        self.assertLess(commit_gate, outcome_event)
        self.assertIn('"source_trade_commit_succeeded": True', function_source)

    def test_live_http_request_records_success_and_retry_failure_evidence(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(
            item for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef) and item.name == "_request_json"
        )
        function_source = ast.get_source_segment(source, node)
        self.assertIn("provider_http_request_success", function_source)
        self.assertIn("provider_http_request_failed", function_source)
        self.assertIn("attempt_count", function_source)
        self.assertIn("retry_reasons", function_source)
        self.assertNotIn('"api_key": api_key', function_source)

    def test_indicator_pipeline_traces_volume_column_presence_and_quality(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(
            item for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef) and item.name == "calculate_indicators"
        )
        function_source = ast.get_source_segment(source, node)
        for required in (
            "volume_column_validation", "volume_column_present",
            "invalid_volume_count", "negative_volume_count", "volume_available",
        ):
            self.assertIn(required, function_source)

    def test_live_volume_vwap_and_atr_trace_input_quality(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        by_name = {
            item.name: ast.get_source_segment(source, item)
            for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef)
        }
        for function_name in ("indicator_volume", "indicator_vwap"):
            self.assertIn("invalid_volume_count", by_name[function_name])
            self.assertIn("negative_volume_count", by_name[function_name])
            self.assertIn("volume_input_sanitization", by_name[function_name])
        self.assertIn("invalid_ohlc_rows", by_name["_atr_series"])
        self.assertIn("atr_warmup_or_invalid_count", by_name["_atr_series"])

    def test_live_adx_trace_records_smoothing_and_zero_denominator_branches(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(
            item for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef) and item.name == "_wilder_adx_components"
        )
        function_source = ast.get_source_segment(source, node)
        for required in (
            "initial_wilder_smoothing_sums",
            "zero_atr_skips",
            "zero_directional_total",
            "adx_initial_mean",
            "adx_smoothing_updates",
            "valid_dx_count",
        ):
            self.assertIn(required, function_source)


    def test_bollinger_trace_includes_previous_price_and_formula_inputs(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(item for item in ast.walk(tree)
                    if isinstance(item, ast.FunctionDef) and item.name == "indicator_bollinger")
        function_source = ast.get_source_segment(source, node)
        for required in ("previous_close", "price_change", "position_formula",
                         "middle_missing_count", "std_missing_count"):
            self.assertIn(required, function_source)

    def test_trend_atr_regime_and_feature_normalization_emit_formula_evidence(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        by_name = {
            item.name: ast.get_source_segment(source, item)
            for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef)
        }
        for required in ("sma20_series", "sma50_series", "sma20_missing_count",
                         "sma50_missing_count", "bullish_alignment", "bearish_alignment"):
            self.assertIn(required, by_name["indicator_trend"])
        for required in ("volatility_regime_decision", "high_volatility",
                         "low_volatility", "normal_volatility"):
            self.assertIn(required, by_name["indicator_atr_context"])
        for required in ("was_clamped", "pre_clamp_value", "safe_numeric_fallback_used"):
            self.assertIn(required, by_name["_normalise_feature"])



    def test_final_decision_traces_layer_eligibility_weights_and_no_trade_reason(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(item for item in ast.walk(tree)
                    if isinstance(item, ast.FunctionDef) and item.name == "make_final_decision")
        function_source = ast.get_source_segment(source, node)
        for required in ("component_eligibility", "exclusion_reason",
                         "weighted_numerator", "total_available_weight",
                         "aggregation_mode", "strong_historical_evidence_veto",
                         "combined_confidence_below_minimum", "confidence_gate_passed"):
            self.assertIn(required, function_source)

    def test_final_decision_keeps_available_evidence_renormalization_formula(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(item for item in ast.walk(tree)
                    if isinstance(item, ast.FunctionDef) and item.name == "make_final_decision")
        function_source = ast.get_source_segment(source, node)
        self.assertIn("weighted_numerator / total_weight", function_source)
        self.assertIn("indicator_fallback_no_available_weight", function_source)
        self.assertIn('hist_status == "STRONG"', function_source)

    def test_ml_training_requires_persisted_model_before_reporting_trained(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(item for item in ast.walk(tree)
                    if isinstance(item, ast.FunctionDef) and item.name == "_train_ml_model")
        function_source = ast.get_source_segment(source, node)
        self.assertIn("training_class_diversity_gate", function_source)
        self.assertIn("trained_model_persistence_result", function_source)
        self.assertIn('"TRAINED_NOT_PERSISTED"', function_source)
        self.assertIn("if not persisted", function_source)
        self.assertIn('"persisted": True', function_source)

    def test_telegram_delivery_is_correlated_and_never_logs_message_or_credentials(self):

        source_path = Path(__file__).resolve().parents[2] / "main.py"

        source = source_path.read_text(encoding="utf-8")

        tree = ast.parse(source)

        node = next(item for item in ast.walk(tree)

                    if isinstance(item, ast.FunctionDef) and item.name == "send_telegram_msg")

        function_source = ast.get_source_segment(source, node)

        for required in ("trace_id=None", "trade_id=None", "message_type=\"unknown\"",

                         "telegram_delivery_skipped", "telegram_delivery_accepted",

                         "telegram_delivery_rejected", "telegram_delivery_failed",

                         "message_body_logged", "credentials_or_chat_id_logged"):

            self.assertIn(required, function_source)

        self.assertIn('deliver_trade_message(saved_id, "entry"', source)

        self.assertIn('deliver_trade_message(trade_id, "result"', source)


    def test_retry_delivery_recovers_trace_id_from_persisted_trade_metadata(self):

        source_path = Path(__file__).resolve().parents[2] / "main.py"

        source = source_path.read_text(encoding="utf-8")

        tree = ast.parse(source)

        node = next(item for item in ast.walk(tree)

                    if isinstance(item, ast.FunctionDef) and item.name == "retry_unsent_messages")

        function_source = ast.get_source_segment(source, node)

        self.assertIn("final_decision_meta", function_source)

        self.assertIn("guardian_trace_id", function_source)

        self.assertIn("trace_id=trace_id", function_source)

        self.assertIn("message_type=\"entry_retry\"", function_source)

        self.assertIn("message_type=\"result_retry\"", function_source)


    def test_ml_prediction_unavailable_gates_and_errors_are_traced(self):
        source_path = Path(__file__).resolve().parents[2] / "main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(item for item in ast.walk(tree)
                    if isinstance(item, ast.FunctionDef) and item.name == "ml_predict")
        function_source = ast.get_source_segment(source, node)
        for required in ("ml_enabled_gate", "model_availability_gate",
                         "minimum_model_training_samples_gate",
                         "model_weight_json_validation",
                         "prediction_vector_or_formula_failure"):
            self.assertIn(required, function_source)

    def test_market_data_request_helpers_have_explicit_formula_evidence(self):
        source = """
def get_market_data(symbol, api_key, outputsize=100):
    if not api_key:
        _guardian_formula_trace('market_data.single_request', 'missing_api_key_gate')
        return None
    data = _request_json(_api_url(symbol, api_key), 10)
    values = _extract_values(data, symbol)
    _guardian_formula_trace('market_data.single_request', 'provider_request_and_extraction',
                            outputs={'candle_count': len(values) if values else 0})
    return values

def get_market_data_window(symbol, api_key, start_dt, end_dt):
    data = _request_json(_api_url(symbol, api_key, start_dt, end_dt), 10)
    values = _extract_values(data, symbol)
    _guardian_formula_trace('market_data.window_request', 'provider_window_request_and_extraction')
    return values

def get_batch_market_data(symbols_list, api_key, outputsize=100):
    data = _request_json('safe-url', 10)
    result = {symbol: _extract_values(data, symbol) for symbol in symbols_list}
    _guardian_formula_trace('market_data.batch_request', 'batch_symbol_extraction_summary',
                            outputs={'successful_symbol_count': len(result)})
    return result
"""
        report = audit_source(source)
        self.assertEqual(report["counts"]["formula_steps_partial"], 3)
        self.assertEqual(report["counts"]["boundary_only"], 0)
        self.assertEqual(report["counts"]["full_intermediate_capture"], 0)

    def test_same_named_nested_and_class_calculations_are_not_overwritten(self):
        source = """
class Indicators:
    def indicator_rsi(self, values):
        return sum(values)

    class Nested:
        def indicator_rsi(self, values):
            _guardian_formula_trace('nested.rsi', 'sum')
            return sum(values)

def outer():
    def indicator_rsi(values):
        return sum(values)
    return indicator_rsi([1, 2])
"""
        report = audit_source(source)
        matches = [x for x in report["functions"] if x["function"] == "indicator_rsi"]
        self.assertEqual(len(matches), 3)
        self.assertEqual(
            {x["qualified_name"] for x in matches},
            {"Indicators.indicator_rsi", "Indicators.Nested.indicator_rsi",
             "outer.indicator_rsi"},
        )
        levels = {x["qualified_name"]: x["trace_level"] for x in matches}
        self.assertEqual(levels["Indicators.indicator_rsi"], "NOT_INSTRUMENTED")
        self.assertEqual(levels["Indicators.Nested.indicator_rsi"], "FORMULA_STEPS_PARTIAL")
        self.assertEqual(levels["outer.indicator_rsi"], "NOT_INSTRUMENTED")

    def test_nested_trace_call_does_not_make_parent_look_traced(self):
        report = audit_source("""
def indicator_parent(values):
    def helper():
        _guardian_formula_trace('helper', 'step')
    return sum(values)
""")
        parent = next(x for x in report["functions"] if x["qualified_name"] == "indicator_parent")
        self.assertEqual(parent["trace_level"], "NOT_INSTRUMENTED")


    def test_numeric_sanitization_helpers_are_visible_as_aggregated(self):
        source = """
def _safe_float(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default

def _clamp(value, low=0, high=1):
    return max(low, min(high, value))

def _opinion(signal, strength=0):
    return {"signal": signal, "strength": _clamp(strength)}
"""
        report = audit_source(source)
        items = {item["function"]: item for item in report["functions"]}
        for name in ("_safe_float", "_clamp", "_opinion"):
            self.assertEqual(items[name]["trace_level"], "AGGREGATED_IN_CALLER")
            self.assertTrue(items[name]["aggregation_owner"])

    def test_aggregated_helpers_are_identified(self):
        source = """
def _recency_weight(age_days):
    return 0.5 ** age_days
"""
        report = audit_source(source)
        item = report["functions"][0]
        self.assertEqual(item["trace_level"], "AGGREGATED_IN_CALLER")
        self.assertEqual(item["aggregation_owner"], "_recency_weighted_statistics")


    def test_nested_trace_call_is_not_misattributed_to_parent_calculation(self):
        report = audit_source("""
def indicator_outer(values):
    def indicator_inner():
        _guardian_formula_trace("inner", "step", intermediates={"x": 1})
        return 1
    return indicator_inner()
""")
        outer = next(x for x in report["functions"] if x["qualified_name"] == "indicator_outer")
        nested = next(x for x in report["functions"] if x["qualified_name"] == "indicator_outer.indicator_inner")
        self.assertEqual(outer["trace_level"], "NOT_INSTRUMENTED")
        self.assertEqual(nested["trace_level"], "FORMULA_STEPS_PARTIAL")

    def test_same_named_class_methods_keep_distinct_qualified_names(self):
        report = audit_source("""
class Fast:
    def indicator_value(self, values):
        return sum(values)
class Slow:
    def indicator_value(self, values):
        _guardian_formula_trace("slow", "sum", intermediates={"value": sum(values)})
        return sum(values)
""")
        items = {x["qualified_name"]: x for x in report["functions"]}
        self.assertEqual(items["Fast.indicator_value"]["trace_level"], "NOT_INSTRUMENTED")
        self.assertEqual(items["Slow.indicator_value"]["trace_level"], "FORMULA_STEPS_PARTIAL")
        self.assertEqual(len(items), 2)


    def test_nested_same_named_numeric_helper_is_not_assumed_aggregated(self):
        report = audit_source("""
def indicator_parent(values):
    def _safe_float(value):
        return float(value)
    return _safe_float(values[0])
""")
        item = next(x for x in report["functions"]
                    if x["qualified_name"] == "indicator_parent._safe_float")
        self.assertEqual(item["trace_level"], "NOT_INSTRUMENTED")
        self.assertIsNone(item["aggregation_owner"])


    def test_module_level_numeric_helper_keeps_aggregation_owner(self):
        report = audit_source("""
def _safe_float(value):
    return float(value)
""")
        item = next(x for x in report["functions"] if x["qualified_name"] == "_safe_float")
        self.assertEqual(item["trace_level"], "AGGREGATED_IN_CALLER")
        self.assertEqual(item["aggregation_owner"], "callers (finite numeric validation)")



if __name__ == "__main__":
    unittest.main()

# Keep the Telegram delivery regression checks in the branch CI run.
