import unittest
from guardian.lifecycle_integrity import reconcile_trade_lifecycle


def event(trade_id=7, message_type="entry", operation="telegram_delivery_accepted",
          accepted=True):
    return {"component": "notification.telegram", "operation": operation,
            "occurred_at": "2026-12-11T10:00:00+00:00",
            "inputs": {"trade_id": trade_id, "message_type": message_type},
            "outputs": {"provider_accepted": accepted}}


class LifecycleIntegrityTests(unittest.TestCase):
    def test_normal_entry_and_result_success(self):
        trade = {"id": 7, "msg_sent": True, "result_sent": True,
                 "guardian_trace_id": "trace", "status": "COMPLETED"}
        self.assertEqual(reconcile_trade_lifecycle(
            [trade], [event(), event(message_type="result")]), [])

    def test_provider_accepted_but_flag_false(self):
        trade = {"id": 7, "msg_sent": False, "result_sent": False,
                 "guardian_trace_id": "trace"}
        findings = reconcile_trade_lifecycle([trade], [event()])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["evidence"]["classification"],
                         "confirmed_state_mismatch")

    def test_failed_provider_and_false_flag_is_normal(self):
        failed = event(operation="telegram_delivery_failed", accepted=False)
        trade = {"id": 7, "msg_sent": False, "result_sent": False}
        self.assertEqual(reconcile_trade_lifecycle([trade], [failed]), [])

    def test_true_flag_without_trace_is_unverifiable(self):
        trade = {"id": 7, "msg_sent": True, "result_sent": False}
        findings = reconcile_trade_lifecycle([trade], [])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "info")
        self.assertEqual(findings[0]["evidence"]["classification"], "unverifiable")

    def test_legacy_record_is_not_declared_failed(self):
        trade = {"id": 8, "msg_sent": True, "result_sent": True,
                 "guardian_trace_id": None, "status": "COMPLETED"}
        findings = reconcile_trade_lifecycle([trade], [])
        self.assertEqual(len(findings), 2)
        self.assertTrue(all(x["evidence"]["classification"] == "unverifiable"
                            for x in findings))

    def test_duplicate_acceptance_events_collapse_to_one_finding(self):
        trade = {"id": 7, "msg_sent": False, "result_sent": False}
        findings = reconcile_trade_lifecycle([trade], [event(), event()])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["evidence"]["provider_acceptance_event_count"], 2)

    def test_missing_trade_id_and_unrelated_events_are_ignored(self):
        trade = {"msg_sent": False, "result_sent": False}
        unrelated = {"component": "outcome.verification", "inputs": {"trade_id": 7}}
        self.assertEqual(reconcile_trade_lifecycle([trade], [unrelated]), [])

