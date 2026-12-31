"""Regression tests for stopping a whole stage after a Telegram rate limit."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon import errors

from app.account_manager import AccountPool, FloodStop
from app.collector import Collector
from app.config import settings
from app.db import Database
from app.models import JobKind
from app.orchestrator import Orchestrator
from app.rate_limiter import RateLimiter


class _ConnectedClient:
    def is_connected(self) -> bool:
        return True


class FloodStopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "flood.db"))
        self.pool = AccountPool(self.db)
        self.acc = self.db.add_account("+989121234567", "flood_session")
        self.db.upsert_chat(-100123, title="Source A", username="source_a", kind="source")
        self.db.upsert_chat(-100124, title="Source B", username="source_b", kind="source")
        self.db.authorize_collection(-100123, "unit-test fixture")
        self.db.authorize_collection(-100124, "unit-test fixture")
        self.db.record_consent(42, "unit-test fixture")

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_collect_all_stops_after_flood_and_keeps_reason(self):
        self.pool.clients[self.acc.id] = _ConnectedClient()
        collector = Collector(self.db, self.pool)
        failing = AsyncMock(side_effect=FloodStop("Long FloodWait (900s) while scanning chat=1"))
        with patch.object(collector, "collect_chat", new=failing):
            results = await collector.collect_all()
        self.assertEqual(failing.await_count, 1)
        self.assertEqual(len(results), 1)
        self.assertIn("FloodWait", results[0]["error"])

    async def test_collect_chat_peer_flood_marks_account_and_raises(self):
        class PeerFloodClient(_ConnectedClient):
            async def get_entity(self, entity_id):
                return SimpleNamespace(id=entity_id, title="Source A")

            def iter_messages(self, entity, max_id=None, limit=None):
                async def gen():
                    raise errors.PeerFloodError(request=SimpleNamespace())
                    yield  # pragma: no cover

                return gen()

        self.pool.clients[self.acc.id] = PeerFloodClient()
        collector = Collector(self.db, self.pool)
        with self.assertRaises(FloodStop) as ctx:
            await collector.collect_chat(
                self.db.get_chat(-100123), self.acc, lookback_days=30, max_messages=5
            )
        self.assertIn("PeerFlood", str(ctx.exception))
        account = self.db.get_account(self.acc.id)
        self.assertEqual(account.status, "cooldown")
        self.assertIsNotNone(account.flood_until)

    async def test_join_sources_stops_remaining_chats_after_flood(self):
        orch = Orchestrator(self.db, self.pool, RateLimiter())
        join_mock = AsyncMock(side_effect=FloodStop("FloodWait (42s) on account=1; operation stopped"))
        with (
            patch.object(settings, "enable_real_actions", True),
            patch.object(orch.joiner, "join", new=join_mock),
        ):
            count = await orch._join_sources()
        self.assertEqual(count, 0)
        self.assertEqual(join_mock.await_count, 1)
        self.assertTrue(any("FloodWait" in reason for reason in orch._join_errors))

    async def test_pipeline_records_flood_reason_on_parent_job(self):
        orch = Orchestrator(self.db, self.pool, RateLimiter())
        job_id = self.db.create_job(JobKind.JOIN)
        join_mock = AsyncMock(side_effect=FloodStop("FloodWait (42s) on account=1; operation stopped"))
        with (
            patch.object(settings, "enable_real_actions", True),
            patch.object(orch.joiner, "join", new=join_mock),
        ):
            await orch._execute(job_id, JobKind.JOIN)
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "partial")
        self.assertIn("FloodWait", job["error"])


if __name__ == "__main__":
    unittest.main()
