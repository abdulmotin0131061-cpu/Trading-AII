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
        calls = []
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            if isinstance(child.func, ast.Name):
                name = child.func.id
            elif isinstance(child.func, ast.Attribute):
                name = child.func.attr
            else:
                continue
            calls.append((child.lineno, name))
        commit_lines = [line for line, name in calls if name == "commit"]
        trace_lines = [line for line, name in calls if name == "_guardian_outcome_transaction_trace"]
        self.assertTrue(commit_lines)
        self.assertTrue(trace_lines)
        self.assertGreater(min(trace_lines), max(commit_lines))

    def test_draw_and_decisive_outcomes_share_transaction_audit(self):
        body = ast.get_source_segment(self.source, self.functions["complete_trade_and_learn"])
        self.assertIn('if result in {"WIN", "LOSS"}', body)
        self.assertIn('_guardian_outcome_transaction_trace(', body)
        self.assertIn('result, trade_side', body)

    def test_learning_audit_marks_source_transaction_committed(self):
        body = ast.get_source_segment(self.source, self.functions["complete_trade_and_learn"])
        self.assertIn('"source_transaction_committed": True', body)
        self.assertIn("learning_update_count=sum(int(item.get", body)
        self.assertIn("update_attempt_count=len(learning_updates)", body)

    def test_guardian_trace_failure_is_non_blocking(self):
        helper = ast.get_source_segment(self.source, self.functions["_guardian_outcome_transaction_trace"])
        body = ast.get_source_segment(self.source, self.functions["complete_trade_and_learn"])
        self.assertIn("except Exception:", helper)
        self.assertIn("pass", helper)
        self.assertIn("except Exception:", body)
        self.assertIn("return False", body)


if __name__ == "__main__":
    unittest.main()
