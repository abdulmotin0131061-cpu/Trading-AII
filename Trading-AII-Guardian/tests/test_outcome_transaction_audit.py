import ast
import unittest
from pathlib import Path


class OutcomeTransactionAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (Path(__file__).resolve().parents[2] / "main.py").read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {
            node.name: node for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def test_outcome_trace_is_emitted_only_after_commit(self):
        node = self.functions["complete_trade_and_learn"]
        calls = [
            (index, child.func.id)
            for index, child in enumerate(ast.walk(node))
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
        ]
        commit_positions = [i for i, name in calls if name == "commit"]
        trace_positions = [i for i, name in calls if name == "_guardian_outcome_transaction_trace"]
        self.assertTrue(commit_positions)
        self.assertTrue(trace_positions)
        self.assertGreater(min(trace_positions), min(commit_positions))

    def test_draw_and_decisive_outcomes_share_transaction_audit(self):
        body = ast.get_source_segment(cls_source := self.source, self.functions["complete_trade_and_learn"])
        self.assertIn('if result in {"WIN", "LOSS"}', body)
        self.assertIn('_guardian_outcome_transaction_trace(', body)
        self.assertIn('result, trade_side', body)

    def test_learning_audit_marks_source_transaction_committed(self):
        body = ast.get_source_segment(self.source, self.functions["complete_trade_and_learn"])
        self.assertIn('"source_transaction_committed": True', body)
        self.assertIn('"learning_update_count"', body)

    def test_guardian_trace_failure_is_non_blocking(self):
        helper = ast.get_source_segment(self.source, self.functions["_guardian_outcome_transaction_trace"])
        body = ast.get_source_segment(self.source, self.functions["complete_trade_and_learn"])
        self.assertIn("except Exception:", helper)
        self.assertIn("pass", helper)
        self.assertIn("except Exception:", body)
        self.assertIn("return False", body)


if __name__ == "__main__":
    unittest.main()
