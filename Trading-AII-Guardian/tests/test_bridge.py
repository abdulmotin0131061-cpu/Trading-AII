import unittest
from unittest.mock import patch

from guardian.bridge import data_fingerprint, record_stage
from guardian.trace import _safe_value, trace_function


class GuardianBridgeTests(unittest.TestCase):
    def test_sensitive_fields_are_redacted(self):
        value = _safe_value({
            "api_key": "do-not-log",
            "nested": {"telegram_token": "also-secret"},
            "url": "https://example.test/data?apikey=do-not-log&symbol=EURUSD",
        })
        self.assertEqual(value["api_key"], "[REDACTED]")
        self.assertEqual(value["nested"]["telegram_token"], "[REDACTED]")
        self.assertNotIn("do-not-log", value["url"])

    def test_fingerprint_reports_rows_and_hash(self):
        result = data_fingerprint([{"close": 1.2}, {"close": 1.3}])
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(len(result["sha256"]), 64)
        self.assertEqual(result["trace_completeness"], "HASH_ONLY")

    def test_boundary_decorator_records_inputs_and_outputs_without_changing_result(self):
        def calculation(value):
            return value * 3

        with patch("guardian.trace.emit_event") as emit:
            wrapped = trace_function("test.calculation")(calculation)
            self.assertEqual(wrapped(7), 21)

        event = emit.call_args.args[0]
        self.assertEqual(event.inputs["value"], 7)
        self.assertEqual(event.outputs["return"], 21)
        self.assertEqual(event.data_quality["trace_completeness"], "BOUNDARY_ONLY")
        self.assertFalse(event.data_quality["intermediate_formula_values_captured"])

    def test_nested_boundary_traces_share_trace_id_and_redact_api_key(self):
        def inner(api_key):
            return {"ok": True}

        def outer(trace_id):
            return inner("private-api-key")

        with patch("guardian.trace.emit_event") as emit:
            wrapped = trace_function("test.outer")(outer)
            nested = trace_function("test.inner")(inner)
            # Bind the nested wrapper in the outer function's global lookup.
            globals()["inner"] = nested
            try:
                self.assertEqual(wrapped("trace-correlation-id"), {"ok": True})
            finally:
                globals()["inner"] = inner

        events = [call.args[0] for call in emit.call_args_list]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].trace_id, "trace-correlation-id")
        self.assertEqual(events[1].trace_id, "trace-correlation-id")
        self.assertEqual(events[1].inputs["api_key"], "[REDACTED]")

    def test_record_stage_is_observational(self):
        with patch("guardian.bridge.emit_event") as emit:
            event_id = record_stage(
                trace_id="trace-test",
                component="indicator.rsi",
                operation="rsi",
                symbol="EUR/USD",
                parameters={"period": 14},
                outputs={"rsi": 51.2},
            )
        self.assertTrue(event_id)
        emit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
