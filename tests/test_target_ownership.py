"""Ownership gate tests for set_target and migration."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.account_manager import AccountPool
from app.config import settings
from app.db import Database
from app.migrator import Migrator
from app.models import MemberRecord
from app.orchestrator import Orchestrator
from app.rate_limiter import RateLimiter


class _Client:
    def __init__(self):
        self.calls = 0
        self._self_id = 999

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Fake Chat", username="fakechat")

    async def __call__(self, request):
        self.calls += 1
        return SimpleNamespace()


class OwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "own.db"))
        self.pool = AccountPool(self.db)
        self.limiter = RateLimiter()
        self.acc = self.db.add_account("+989121234567", "own_session")
        self.db.set_account_status(self.acc.id, "active")
        self.client = _Client()
        self.pool.clients[self.acc.id] = self.client
        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        self.db.upsert_chat(-100999, title="Owned Target", username="owned", kind="target")
        self.db.record_consent(42, "unit-test fixture")
        self.db.record_event(
            42, self.db.get_chat(-100123).id, 1, datetime.now(timezone.utc),
            self.acc.id, MemberRecord(user_id=42, first_name="U"),
        )

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_rejected_new_target_keeps_existing_target(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        with patch.object(settings, "enable_real_actions", False), patch.object(
            AccountPool, "check_admin", new=AsyncMock(return_value=False)
        ):
            with self.assertRaises(RuntimeError):
                await orch.set_target("@not_owned")
        target = self.db.get_target_chat()
        self.assertEqual(target.entity_id, -100999)
        self.assertEqual(target.kind, "target")

    async def test_migration_aborts_when_admin_rights_revoked(self):
        mig = Migrator(self.db, self.pool, self.limiter)
        with patch.object(settings, "enable_real_actions", True), patch.object(
            AccountPool, "check_admin", new=AsyncMock(return_value=False)
        ):
            job_id = mig.create_job(resume_existing=False)
            summary = await mig.run_job(job_id)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(self.client.calls, 0)
        self.assertEqual(self.db.get_job(job_id)["error"],
                         "Target group is not administered by any connected account")

    async def test_orchestrator_preflight_rejects_revoked_target(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        with patch.object(settings, "owned_target_only", True), patch.object(
            AccountPool, "check_admin", new=AsyncMock(return_value=False)
        ):
            with self.assertRaises(RuntimeError):
                await orch._ensure_target_owned()


if __name__ == "__main__":
    unittest.main()
