"""Small local smoke test for the trace contract."""
import logging
from guardian.trace import trace_step

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def main() -> None:
    trace_id = "8b0c2a2f-0f3d-4d0c-9f30-9c2f4e6f7a11"
    closes = [1.1000, 1.1010, 1.0990]
    with trace_step(
        component="smoke.example_indicator",
        operation="example_average",
        trace_id=trace_id,
        symbol="EUR/USD",
        timeframe="1min",
        inputs={"close": closes},
        parameters={"window": 3},
        code_version="smoke-test",
    ) as audit:
        total = sum(closes)
        audit["intermediates"]["sum_close"] = total
        audit["outputs"]["average_close"] = total / len(closes)
    print("Guardian trace smoke test emitted. Check the GUARDIAN_TRACE log line.")


if __name__ == "__main__":
    main()
