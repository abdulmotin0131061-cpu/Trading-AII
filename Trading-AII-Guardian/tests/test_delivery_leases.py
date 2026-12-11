import ast
import unittest
from pathlib import Path


class DeliveryLeaseSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source_path = Path(__file__).resolve().parents[2] / "main.py"
        cls.source = cls.source_path.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.functions = {
            node.name: ast.get_source_segment(cls.source, node)
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def test_atomic_claim_uses_conditional_update_and_expiring_lease(self):
        body = self.functions["claim_message_delivery"]
        self.assertIn("UPDATE trades SET", body)
        self.assertIn("RETURNING id", body)
        self.assertIn("make_interval(mins => %s)", body)
        self.assertIn("msg_sent", body)
        self.assertIn("result_sent", body)

    def test_delivery_claim_is_acquired_before_provider_send(self):
        body = self.functions["deliver_trade_message"]
        self.assertLess(body.index("claim_message_delivery"),
                        body.index("send_telegram_msg"))
        self.assertLess(body.index("send_telegram_msg"),
                        body.index("mark_message_sent"))

    def test_failed_provider_releases_claim_but_success_persists_sent_flag(self):
        body = self.functions["deliver_trade_message"]
        self.assertIn("release_message_delivery", body)
        self.assertIn("return mark_message_sent", body)

    def test_sent_flag_update_clears_the_claim_lease(self):
        body = self.functions["mark_message_sent"]
        self.assertIn("claimed_column", body)
        self.assertIn("=NULL", body)
        self.assertIn('message_type not in {"entry", "result"}', body)

    def test_retry_worker_uses_claimed_delivery_helper_for_both_stages(self):
        body = self.functions["retry_unsent_messages"]
        self.assertIn('deliver_trade_message(row["id"], "entry"', body)
        self.assertIn('deliver_trade_message(row["id"], "result"', body)

    def test_entry_and_result_initial_delivery_use_the_same_claim_path(self):
        self.assertIn('deliver_trade_message(saved_id, "entry"', self.source)
        self.assertIn('deliver_trade_message(trade_id, "result"', self.source)

    def test_lease_columns_are_added_migration_safely(self):
        for column in ("entry_delivery_claimed_at", "result_delivery_claimed_at",
                       "entry_delivery_attempts", "result_delivery_attempts"):
            self.assertIn("ADD COLUMN IF NOT EXISTS " + column, self.source)

    def test_ambiguous_telegram_outcome_keeps_lease_without_immediate_retry(self):
        body = self.functions["deliver_trade_message"]
        self.assertIn("if accepted is None", body)
        self.assertLess(body.index("if accepted is None"),
                        body.index("release_message_delivery"))
        sender = self.functions["send_telegram_msg"] if "send_telegram_msg" in self.functions else ""
        self.assertIn("return None", sender)


if __name__ == "__main__":
    unittest.main()
