"""Opt-in integration tests against a disposable, dedicated PostgreSQL test database.

These tests create and drop only a uniquely named schema. They refuse URLs that
point at configured runtime/source databases or whose database name lacks "test".
"""
from __future__ import annotations

import os
import unittest
from dataclasses import replace
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from guardian import audit_store


TEST_URL = os.getenv("GUARDIAN_TEST_DATABASE_URL", "").strip()


@unittest.skipUnless(TEST_URL, "GUARDIAN_TEST_DATABASE_URL is not configured")
class PostgreSQLAuditIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        details = conninfo_to_dict(TEST_URL)
        dbname = str(details.get("dbname", "")).lower()
        if "test" not in dbname:
            raise RuntimeError("Refusing integration tests: test database name must contain 'test'.")
        target_identity = (
            str(details.get("host", "localhost")).lower(),
            str(details.get("port", "5432")),
            dbname,
        )
        for key in ("GUARDIAN_DATABASE_URL", "DATABASE_URL",
                    "TRADING_AII_READONLY_DATABASE_URL"):
            configured = os.getenv(key, "").strip()
            if configured:
                source = conninfo_to_dict(configured)
                source_identity = (
                    str(source.get("host", "localhost")).lower(),
                    str(source.get("port", "5432")),
                    str(source.get("dbname", "")).lower(),
                )
                if source_identity == target_identity:
                    raise RuntimeError(f"Refusing integration tests: test database matches {key}.")
        cls.schema = "guardian_it_" + uuid4().hex[:12]
        with psycopg.connect(TEST_URL, autocommit=True, connect_timeout=8) as conn:
            conn.execute(f'CREATE SCHEMA "{cls.schema}"')
        cls.scoped_url = make_conninfo(
            TEST_URL, options=f"-c search_path={cls.schema}"
        )
        cls.original_settings = audit_store.settings
        audit_store.settings = replace(
            audit_store.settings, audit_database_url=cls.scoped_url
        )
        audit_store.initialize_database()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "original_settings"):
            audit_store.settings = cls.original_settings
        if hasattr(cls, "schema"):
            with psycopg.connect(TEST_URL, autocommit=True, connect_timeout=8) as conn:
                conn.execute(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE')

    def test_schema_initializes_and_trace_insert_is_idempotent(self):
        trace_id = str(uuid4())
        event_id = str(uuid4())
        event = {
            "event_id": event_id,
            "trace_id": trace_id,
            "occurred_at": "2026-12-21T03:00:00+00:00",
            "event_type": "integration_test",
            "component": "test",
            "operation": "persist_once",
            "status": "ok",
            "payload": {"safe": True},
        }
        audit_store.save_trace_event(event)
        audit_store.save_trace_event(event)
        total, rows = audit_store.get_trace_event_page(trace_id, page=1, page_size=10)
        self.assertEqual(total, 1)
        self.assertEqual(rows[0]["payload"]["payload"], {"safe": True})

    def test_issue_upsert_and_status_transition_persist(self):
        issue_id = "integration-" + uuid4().hex
        audit_store.upsert_issue(
            issue_id=issue_id, fingerprint="fp-" + uuid4().hex,
            title="Integration issue", severity="low",
            evidence={"source": "postgres-integration-test"},
        )
        audit_store.update_issue_status(issue_id, "acknowledged", "verified in test")
        issue = audit_store.get_issue(issue_id)
        self.assertIsNotNone(issue)
        self.assertEqual(issue["status"], "acknowledged")
        self.assertEqual(issue["user_decisions"][-1]["note"], "verified in test")


    def test_notification_claim_is_atomic_and_retryable_after_release(self):
        issue_id = "integration-" + uuid4().hex
        audit_store.upsert_issue(
            issue_id=issue_id, fingerprint="fp-" + uuid4().hex,
            title="Notification dedup test", severity="low",
        )
        self.assertTrue(audit_store.claim_issue_notification(issue_id, cooldown_hours=6))
        self.assertFalse(audit_store.claim_issue_notification(issue_id, cooldown_hours=6))
        audit_store.release_issue_notification(issue_id)
        self.assertTrue(audit_store.claim_issue_notification(issue_id, cooldown_hours=6))

    def test_improvement_proposal_requires_valid_lifecycle_transitions(self):
        issue_id = "integration-" + uuid4().hex
        audit_store.upsert_issue(
            issue_id=issue_id, fingerprint="fp-" + uuid4().hex,
            title="Proposal lifecycle test", severity="low",
        )
        proposal_id = audit_store.create_improvement_proposal({
            "issue_id": issue_id,
            "title": "Offline validation proposal",
            "rationale": "Integration test evidence only.",
            "proposed_action": "Run isolated validation; do not change live strategy.",
            "risk_level": "low",
            "validation_plan": {"mode": "offline"},
            "evidence": {"source": "postgres-integration-test"},
        })
        self.assertTrue(proposal_id)
        audit_store.update_improvement_proposal_status(
            proposal_id, "approved_for_testing", "explicit test approval"
        )
        audit_store.update_improvement_proposal_status(proposal_id, "testing")
        audit_store.update_improvement_proposal_status(proposal_id, "passed")
        proposal = audit_store.get_improvement_proposal(proposal_id)
        self.assertEqual(proposal["status"], "passed")
        self.assertEqual(proposal["user_decisions"][-1]["status"], "passed")
        with self.assertRaises(ValueError):
            audit_store.update_improvement_proposal_status(proposal_id, "testing")

    def test_schema_initialization_is_repeatable(self):
        audit_store.initialize_database()
        audit_store.initialize_database()
        self.assertEqual(audit_store.recent_issues(limit=1).__class__, list)


if __name__ == "__main__":
    unittest.main()
