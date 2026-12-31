"""Regression tests for dead migration jobs and pause/stop across stages."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.account_manager import AccountPool
from app.collector import Collector
from app.config import settings
from app.control import wait_while_paused
from app.db import Database
from app.migrator import Migrator
from app.models import utcnow
from app.rate_limiter import RateLimiter


class _Client:
    def __init__(self):
        self.iterated = 0
        self._self_id = 999

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Fake Chat", username="fakechat")

    def iter_messages(self, entity, max_id=None, limit=None):
        self.iterated += 1

        async def gen():
            return
            yield  # pragma: no cover

        return gen()


class JobLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "jobs.db"))
        self.pool = AccountPool(self.db)
        self.limiter = RateLimiter()
        self.acc = self.db.add_account("+989121234567", "jobs_session")
        self.db.set_account_status(self.acc.id, "active")
        self.pool.clients[self.acc.id] = _Client()
        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        self.db.authorize_collection(-100123, "unit-test fixture")
        self.db.upsert_chat(-100999, title="Target", username="tgt", kind="target")
        self.db.record_consent(1, "unit-test fixture")

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_dead_migration_job_does_not_block_new_jobs(self):
        job_id = self.db.create_job("migrate", {"target_entity_id": -100999})
        self.db.add_job_item(job_id, user_id=55, entity_id=-100999)
        item = self.db.next_job_item(job_id, utcnow())
        self.db.finish_job_item(item["id"], "failed", "permanent_error")
        self.db.update_job(job_id, "partial")

        self.assertIsNone(self.db.find_resumable_migration())
        mig = Migrator(self.db, self.pool, self.limiter)
        from app.account_manager import AccountPool

        with patch.object(settings, "enable_real_actions", True), patch.object(
            AccountPool, "check_admin", new=AsyncMock(return_value=True)
        ), patch("app.migrator.asyncio.sleep", side_effect=AssertionError("should not idle-wait")):
            summary = await mig.run_job(job_id)
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["failed"], 1)

    async def test_stop_flag_prevents_collection(self):
        self.db.set_flag("stop", "1")
        collector = Collector(self.db, self.pool)
        results = await collector.collect_all()
        self.assertEqual(results, [])
        self.assertEqual(self.pool.clients[self.acc.id].iterated, 0)

    async def test_pause_blocks_then_resumes_or_stops(self):
        self.db.set_flag("paused", "1")

        async def resume_on_tick(_poll):
            self.db.set_flag("paused", "0")

        with patch("app.control.asyncio.sleep", side_effect=resume_on_tick):
            self.assertTrue(await wait_while_paused(self.db))
        self.assertFalse(self.db.pause_requested)

        self.db.set_flag("paused", "1")
        self.db.set_flag("stop", "1")

        async def stop_tick(_poll):
            return None

        with patch("app.control.asyncio.sleep", side_effect=stop_tick):
            self.assertFalse(await wait_while_paused(self.db))


if __name__ == "__main__":
    unittest.main()
