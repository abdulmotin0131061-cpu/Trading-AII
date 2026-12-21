import unittest
from unittest.mock import patch

from guardian import trace


class TraceSafetyTests(unittest.TestCase):
    def test_redacts_url_password_bearer_query_and_nested_secret_fields(self):
        value = {
            "connection": "postgresql://guardian:very-secret@db.example/app",
            "header": "Bearer abc.def.ghi",
            "request": "https://api.example/path?apikey=key-secret&other=ok",
            "nested": {"message": "bot123456:telegram-secret-value-long-123456789"},
        }
        safe = trace._safe_value(value)
        rendered = repr(safe)
        for secret in ("very-secret", "abc.def.ghi", "key-secret", "telegram-secret"):
            self.assertNotIn(secret, rendered)
        self.assertIn("[REDACTED]", rendered)
        self.assertIn("other=ok", rendered)

    def test_redacts_oauth_and_signed_url_query_secrets(self):
        value = (
            "https://api.example/data?access_token=oauth-secret"
            "&client_secret=client-secret&signature=signed-secret&keep=visible"
        )
        safe = trace._safe_value(value)
        for secret in ("oauth-secret", "client-secret", "signed-secret"):
            self.assertNotIn(secret, safe)
        self.assertIn("keep=visible", safe)

    def test_redacts_plain_text_api_key_and_authorization_headers(self):
        value = (
            "x-api-key: header-secret Authorization: Basic dXNlcjpwYXNz "
            "cookie: session-cookie"
        )
        safe = trace._safe_value(value)
        for secret in ("header-secret", "dXNlcjpwYXNz", "session-cookie"):
            self.assertNotIn(secret, safe)
        self.assertIn("[REDACTED]", safe)

    def test_redacts_nested_cookie_and_private_key_fields(self):
        safe = trace._safe_value({
            "cookie": "session=private-cookie",
            "private_key": "private-material",
            "message": "safe",
        })
        self.assertEqual(safe["cookie"], "[REDACTED]")
        self.assertEqual(safe["private_key"], "[REDACTED]")
        self.assertEqual(safe["message"], "safe")

    def test_redacts_url_credentials_for_non_postgres_schemes(self):
        safe = trace._safe_value("https://alice:password123@example.org/private")
        self.assertNotIn("password123", safe)
        self.assertIn("https://alice:[REDACTED]@example.org/private", safe)

    def test_unserializable_object_repr_is_never_logged(self):
        class SecretObject:
            def __repr__(self):
                return "SecretObject(api_key='must-not-leak')"

        safe = trace._safe_value(SecretObject())
        self.assertEqual(safe, "[UNSERIALIZABLE:SecretObject]")
        self.assertNotIn("must-not-leak", safe)

    def test_persistence_retries_transient_failures_then_succeeds(self):
        before = trace.get_trace_writer_health()["persistence_retry_attempts"]
        with patch("guardian.audit_store.save_trace_event", side_effect=[OSError("temporary"), None]) as save, \
             patch.object(trace.time, "sleep") as sleep:
            self.assertTrue(trace._persist_event_with_retry({"event_id": "e1"}))
        self.assertEqual(save.call_count, 2)
        sleep.assert_called_once_with(0.5)
        self.assertEqual(
            trace.get_trace_writer_health()["persistence_retry_attempts"], before + 1
        )

    def test_persistence_stops_after_bounded_attempts(self):
        with patch("guardian.audit_store.save_trace_event", side_effect=OSError("offline")) as save, \
             patch.object(trace.time, "sleep") as sleep:
            self.assertFalse(trace._persist_event_with_retry({"event_id": "e2"}, attempts=3))
        self.assertEqual(save.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_retry_attempt_count_is_bounded(self):
        for attempts in (0, -1, 6):
            with self.subTest(attempts=attempts), self.assertRaises(ValueError):
                trace._persist_event_with_retry({}, attempts=attempts)


if __name__ == "__main__":
    unittest.main()
