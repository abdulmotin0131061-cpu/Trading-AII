from pathlib import Path
import unittest


class GuardianSchemaIndexTests(unittest.TestCase):
    def test_pending_paper_recovery_has_trace_join_index(self):
        schema = (Path(__file__).parents[1] / "guardian" / "schema.sql").read_text()
        self.assertIn(
            "idx_guardian_trace_pending_outcomes",
            schema,
        )
        self.assertIn(
            "ON guardian_trace_events(component, occurred_at ASC, trace_id)",
            schema,
        )

    def test_paper_integrity_metrics_have_filter_index(self):
        schema = (Path(__file__).parents[1] / "guardian" / "schema.sql").read_text()
        self.assertIn("idx_guardian_paper_observations_integrity_time", schema)
        self.assertIn(
            "ON guardian_paper_observations(result_integrity, occurred_at DESC)",
            schema,
        )


if __name__ == "__main__":
    unittest.main()
