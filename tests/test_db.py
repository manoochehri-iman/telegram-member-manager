"""Persistence tests using a temporary SQLite database."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.db import Database
from app.models import MemberRecord


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_account_upsert_and_normalization(self) -> None:
        acc = self.db.add_account("989121234567", "989121234567")
        self.assertEqual(acc.phone, "+989121234567")
        acc2 = self.db.add_account("+989121234567", "989121234567")
        self.assertEqual(acc2.id, acc.id)
        self.assertEqual(len(self.db.list_accounts()), 1)

    def test_chat_and_member_events_idempotent(self) -> None:
        chat = self.db.upsert_chat(-1001234567890, title="Source", username="source_chat")
        self.db.upsert_chat(-1001234567890, title="Source", kind="target")
        stored = self.db.get_chat(-1001234567890)
        self.assertEqual(stored.kind, "target")
        self.assertEqual(self.db.get_target_chat().entity_id, -1001234567890)

        member = MemberRecord(user_id=42, first_name="Ali", username="ali")
        dt = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.db.record_consent(42, "unit-test fixture")
        self.assertTrue(self.db.record_event(42, chat.id, 1, dt, 1, member))
        self.assertFalse(self.db.record_event(42, chat.id, 1, dt, 1, member))
        self.assertTrue(self.db.record_event(42, chat.id, 2, dt, 1, None))

        members = self.db.list_members(min_messages=2)
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0].activity_score, 2)
        self.assertEqual(members[0].sources, [chat.id])

    def test_jobs_and_items(self) -> None:
        job_id = self.db.create_job("migrate", {"limit": 10}, created_by=7)
        self.db.add_job_item(job_id, user_id=1, entity_id=-100)
        self.db.add_job_item(job_id, user_id=1, entity_id=-100)  # duplicate ignored
        self.db.add_job_item(job_id, user_id=2, entity_id=-100)
        counts = self.db.job_counts(job_id)
        self.assertEqual(counts["total"], 2)
        self.assertEqual(counts["pending"], 2)

        item = self.db.next_job_item(job_id, datetime.now(timezone.utc))
        self.db.claim_job_item(item["id"], 3)
        self.db.finish_job_item(item["id"], "done")
        self.assertEqual(self.db.job_counts(job_id)["done"], 1)
        self.db.update_job(job_id, "completed")
        self.assertEqual(self.db.get_job(job_id)["status"], "completed")

    def test_resumable_migration_lookup(self) -> None:
        done = self.db.create_job("migrate")
        self.db.add_job_item(done, user_id=1, entity_id=-100)
        self.db.finish_job_item(self.db.next_job_item(done, datetime.now(timezone.utc))["id"], "done")
        self.db.update_job(done, "completed")
        self.assertIsNone(self.db.find_resumable_migration())

        partial = self.db.create_job("migrate")
        self.db.add_job_item(partial, user_id=2, entity_id=-100)
        self.db.update_job(partial, "partial")
        found = self.db.find_resumable_migration()
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], partial)

    def test_runtime_flags(self) -> None:
        self.assertFalse(self.db.pause_requested)
        self.db.set_flag("paused", "1")
        self.assertTrue(self.db.pause_requested)
        self.db.set_flag("paused", "0")
        self.assertFalse(self.db.pause_requested)


if __name__ == "__main__":
    unittest.main()
