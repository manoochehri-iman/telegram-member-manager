"""Regression tests for audit124 job status, validation, flood containment and mode switching."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon import errors

from app.account_manager import AccountPool
from app.config import settings
from app.db import Database
from app.joiner import Joiner
from app.migrator import Migrator
from app.models import JobKind, JobStatus, MemberRecord
from app.orchestrator import Orchestrator
from app.rate_limiter import RateLimiter
from app.safety import set_live_mode


class _Client:
    def __init__(self, add_error=None):
        self.add_error = add_error
        self._self_id = 999
        self.calls = 0

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Chat", username="chat")

    async def __call__(self, request):
        self.calls += 1
        if self.add_error:
            raise self.add_error
        return SimpleNamespace()


class JobStatusAuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "audit.db"))
        self.pool = AccountPool(self.db)
        self.limiter = RateLimiter()
        self.acc = self.db.add_account("+989121234567", "audit_session")
        self.db.set_account_status(self.acc.id, "active")
        self.client = _Client()
        self.pool.clients[self.acc.id] = self.client
        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        self.db.authorize_collection(-100123, "unit-test fixture")
        self.db.upsert_chat(-100999, title="Target", username="tgt", kind="target")
        self.db.record_consent(42, "unit-test fixture")
        self.db.record_event(
            42, self.db.get_chat(-100123).id, 1, datetime.now(timezone.utc),
            self.acc.id, MemberRecord(user_id=42, first_name="U"),
        )

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_start_validates_before_mutating_database(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        self.assertIsNone(self.db.latest_job())
        with self.assertRaises(RuntimeError):
            orch.start(JobKind.COLLECT, lookback_days=-1)
        with self.assertRaises(RuntimeError):
            orch.start(JobKind.MIGRATE, limit=0)
        self.assertIsNone(self.db.latest_job())
        self.assertFalse(self.db.pause_requested)
        self.assertFalse(self.db.stop_requested)

        self.db.clear_chat_kind("target")
        with self.assertRaises(RuntimeError):
            orch.start(JobKind.MIGRATE)
        self.assertIsNone(self.db.latest_job())

    async def test_start_creates_job_already_running(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        with patch.object(orch, "_execute", new=AsyncMock()):
            job_id = orch.start(JobKind.COLLECT)
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "running")
        self.assertIsNotNone(job["started_at"])
        await orch.active_task

    async def test_pipeline_partial_when_collect_stage_reports_errors(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        job_id = self.db.create_job(JobKind.COLLECT)
        with patch.object(
            orch.collector, "collect_all",
            new=AsyncMock(return_value=[{"chat_id": 1, "title": "S", "error": "FloodWait"}]),
        ):
            await orch._execute(job_id, JobKind.COLLECT)
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "partial")
        self.assertIn("FloodWait", job["error"])

    async def test_pipeline_fails_when_target_ownership_lost(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        job_id = self.db.create_job(JobKind.MIGRATE)
        with patch.object(AccountPool, "check_admin", new=AsyncMock(return_value=False)):
            await orch._execute(job_id, JobKind.MIGRATE)
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "failed")
        self.assertIn("admin", job["error"].lower())

    async def test_pipeline_mirrors_partial_migration_status(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        job_id = self.db.create_job(JobKind.MIGRATE)
        summary = {"job_id": 9, "status": "partial", "error": "Some items remain unfinished"}
        with patch.object(AccountPool, "check_admin", new=AsyncMock(return_value=True)), patch.object(
            orch.migrator, "run_job", new=AsyncMock(return_value=summary)
        ):
            await orch._execute(job_id, JobKind.MIGRATE)
        self.assertEqual(self.db.get_job(job_id)["status"], "partial")

    async def test_cancelled_pipeline_records_stopped_status(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        job_id = self.db.create_job(JobKind.COLLECT)
        started = asyncio.Event()

        async def hang(*_args, **_kwargs):
            started.set()
            await asyncio.sleep(60)

        with patch.object(orch.collector, "collect_all", new=hang):
            task = asyncio.create_task(orch._execute(job_id, JobKind.COLLECT))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "stopped")
        self.assertEqual(job["error"], "Cancelled")

    async def test_migrator_stops_immediately_when_live_disabled(self):
        mig = Migrator(self.db, self.pool, self.limiter)
        with patch.object(settings, "enable_real_actions", True), patch.object(
            AccountPool, "check_admin", new=AsyncMock(return_value=True)
        ):
            job_id = mig.create_job(resume_existing=False)

            async def disable_live(*_args, **_kwargs):
                settings.enable_real_actions = False
                return 0.0

            with patch.object(self.limiter, "acquire", side_effect=disable_live):
                summary = await mig.run_job(job_id)
            settings.enable_real_actions = True
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(self.client.calls, 0)
        self.assertIn("DRY-RUN", summary["error"])

    async def test_migrator_stops_on_flood_without_rotating_account(self):
        self.client.add_error = errors.FloodWaitError(request=SimpleNamespace(), capture=5)
        mig = Migrator(self.db, self.pool, self.limiter)
        with (
            patch.object(settings, "enable_real_actions", True),
            patch.object(AccountPool, "check_admin", new=AsyncMock(return_value=True)),
            patch.object(settings, "flood_wait_max_sleep", 600),
        ):
            job_id = mig.create_job(resume_existing=False)
            summary = await mig.run_job(job_id)
        self.assertEqual(summary["status"], "partial")
        self.assertIn("FloodWait", summary["error"])
        self.assertEqual(self.client.calls, 1)

    async def test_joiner_stops_on_peer_flood_without_account_rotation(self):
        self.client.add_error = errors.PeerFloodError(request=SimpleNamespace())
        self.pool.clients[self.acc.id] = self.client
        joiner = Joiner(self.db, self.pool, self.limiter)
        with patch.object(settings, "enable_real_actions", True), patch.object(
            settings, "jitter_seconds", 0
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await joiner.join("@some_chat", "source")
        self.assertIn("PeerFlood", str(ctx.exception))
        self.assertEqual(self.client.calls, 1)

    async def test_dry_run_migration_marks_parent_job_partial(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        job_id = self.db.create_job(JobKind.MIGRATE)
        with (
            patch.object(settings, "enable_real_actions", False),
            patch.object(AccountPool, "check_admin", new=AsyncMock(return_value=True)),
        ):
            await orch._execute(job_id, JobKind.MIGRATE)
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "partial")
        self.assertIn("DRY-RUN", job["error"])

    async def test_join_stage_failure_marks_parent_job_partial(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        job_id = self.db.create_job(JobKind.JOIN)
        with (
            patch.object(settings, "enable_real_actions", True),
            patch.object(Joiner, "join", new=AsyncMock(side_effect=RuntimeError("join failed"))),
        ):
            await orch._execute(job_id, JobKind.JOIN)
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "partial")
        self.assertTrue(job["error"])

    async def test_joiner_rechecks_live_after_rate_limit_wait(self):
        joiner = Joiner(self.db, self.pool, self.limiter)

        async def disable_live(*_args, **_kwargs):
            settings.enable_real_actions = False
            return 0.0

        with patch.object(settings, "enable_real_actions", True), patch.object(
            self.limiter, "acquire", side_effect=disable_live
        ):
            result = await joiner.join("@some_chat", "source")
        self.assertEqual(result, (None, None))
        self.assertEqual(self.client.calls, 0)

    async def test_join_stage_stops_when_live_disabled_mid_join(self):
        self.db.upsert_chat(-100124, title="Source 2", username="src2", kind="source")
        orch = Orchestrator(self.db, self.pool, self.limiter)
        join_mock = AsyncMock()

        async def disable_and_skip(*_args, **_kwargs):
            settings.enable_real_actions = False
            return None, None

        join_mock.side_effect = disable_and_skip
        with patch.object(settings, "enable_real_actions", True), patch.object(
            orch.joiner, "join", new=join_mock
        ):
            count = await orch._join_sources()
        self.assertEqual(count, 0)
        self.assertEqual(join_mock.await_count, 1)

    async def test_set_live_mode_rejects_ambiguous_env_file(self):
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_text(
                "ENABLE_REAL_ACTIONS=false\nENABLE_REAL_ACTIONS=true\n", encoding="utf-8"
            )
            with patch.object(settings, "enable_real_actions", False):
                with self.assertRaises(ValueError):
                    set_live_mode(True, env_path=env)
            self.assertFalse(settings.enable_real_actions)


if __name__ == "__main__":
    unittest.main()
