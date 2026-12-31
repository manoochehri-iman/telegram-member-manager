"""Regression tests for audit124 account lifecycle, session errors and auth loss."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon import errors

from app.account_manager import AccountPool
from app.config import settings
from app.db import Database
from app.migrator import Migrator
from app.models import MemberRecord, utcnow
from app.rate_limiter import RateLimiter


class _Client:
    def __init__(self, phone: str = "+989121234567") -> None:
        self.phone = phone
        self.session = None
        self._self_id = 999
        self.connected = False
        self.disconnected = 0
        self.authorized = True
        self.start_error: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.started: asyncio.Event | None = None

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        self.connected = True

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def start(self, phone: str | None = None) -> None:
        if self.start_error is not None:
            raise self.start_error

    async def get_me(self):
        return SimpleNamespace(id=999, phone=self.phone, first_name="Test")

    async def disconnect(self) -> None:
        self.disconnected += 1
        self.connected = False


class AccountLifecycleAuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "accounts.db"))
        self.pool = AccountPool(self.db)
        for target, value in (
            ("app.account_manager.settings.session_dir", str(Path(self.tmp.name) / "sessions")),
        ):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        perm = patch("app.account_manager.restrict_private_dir")
        perm.start()
        self.addCleanup(perm.stop)

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_connect_account_reuses_connected_and_replaces_stale_client(self):
        acc = self.db.add_account("+989121234567", "reuse_session")
        created: list[_Client] = []

        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            first = await self.pool.connect_account(acc)
            self.assertIs(first, created[0])
            self.assertEqual(self.db.get_account(acc.id).status, "active")
            self.assertIs(await self.pool.connect_account(acc), first)
            self.assertEqual(len(created), 1)

            created[0].connected = False  # connection silently dropped
            second = await self.pool.connect_account(acc)

        self.assertEqual(len(created), 2)
        self.assertIs(second, created[1])
        self.assertEqual(created[0].disconnected, 1)
        self.assertIs(self.pool.clients[acc.id], second)
        self.assertEqual(self.db.get_account(acc.id).status, "active")

    async def test_concurrent_connect_creates_a_single_client(self):
        acc = self.db.add_account("+989121234567", "race_session")
        created: list[_Client] = []
        gate = asyncio.Event()
        started = asyncio.Event()

        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            client.gate = gate
            client.started = started
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            first = asyncio.create_task(self.pool.connect_account(acc))
            await started.wait()
            second = asyncio.create_task(self.pool.connect_account(acc))
            await asyncio.sleep(0)
            gate.set()
            r1, r2 = await asyncio.gather(first, second)

        self.assertEqual(len(created), 1)
        self.assertIs(r1, created[0])
        self.assertIs(r2, created[0])

    async def test_connect_failures_are_isolated_and_corrupt_session_is_reported(self):
        broken = self.db.add_account("+989121234567", "broken_session")
        good = self.db.add_account("+989121234568", "good_session")
        created: list[_Client] = []

        def factory(session, api_id, api_hash, **kwargs):
            if str(session).endswith("broken_session"):
                raise sqlite3.DatabaseError("file is not a database")
            client = _Client(phone="+989121234568")
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            loaded = await self.pool.load_all()

        self.assertEqual(loaded, 1)
        self.assertEqual(self.db.get_account(broken.id).status, "error")
        self.assertEqual(self.db.get_account(good.id).status, "active")
        self.assertNotIn(broken.id, self.pool.clients)
        self.assertIs(self.pool.clients[good.id], created[0])

    async def test_invalid_session_string_is_contained(self):
        acc = self.db.add_account("+989121234567", "str_session", session_string="not-a-valid-session")
        with patch("app.account_manager.TelegramClient") as client_cls:
            client = await self.pool.connect_account(acc)
        self.assertIsNone(client)
        client_cls.assert_not_called()
        self.assertEqual(self.db.get_account(acc.id).status, "error")

    async def test_cancelled_connect_closes_partial_client(self):
        acc = self.db.add_account("+989121234567", "cancel_session")
        started = asyncio.Event()
        gate = asyncio.Event()
        created: list[_Client] = []

        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            client.started = started
            client.gate = gate
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            task = asyncio.create_task(self.pool.connect_account(acc))
            await started.wait()
            self.assertEqual(len(self.pool._pending), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(created[0].disconnected, 1)
        self.assertEqual(self.pool._pending, {})
        self.assertEqual(self.pool.clients, {})
        self.assertEqual(self.pool._session_locks, {})

    async def test_login_replaces_and_closes_cached_client(self):
        acc = self.db.add_account("+989121234567", "login_session")
        old = _Client()
        old.connected = True
        self.pool.clients[acc.id] = old
        created: list[_Client] = []

        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            logged = await self.pool.login("+989121234567")

        self.assertEqual(logged.id, acc.id)
        self.assertEqual(len(created), 1)
        self.assertIs(self.pool.clients[acc.id], created[0])
        self.assertEqual(old.disconnected, 1)
        self.assertEqual(self.db.get_account(acc.id).status, "active")

    async def test_login_failure_keeps_existing_account_and_disconnects_new_client(self):
        acc = self.db.add_account("+989121234567", "login_fail_session")
        old = _Client()
        old.connected = True
        self.pool.clients[acc.id] = old
        created: list[_Client] = []

        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            client.authorized = False
            client.start_error = RuntimeError("bad login code")
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            with self.assertRaises(RuntimeError):
                await self.pool.login("+989121234567")

        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].disconnected, 1)
        self.assertIs(self.pool.clients[acc.id], old)
        self.assertEqual(old.disconnected, 0)
        self.assertEqual(self.db.get_account(acc.id).status, "active")

    async def test_reconnect_preserves_active_cooldown_until_flood_expires(self):
        acc = self.db.add_account("+989121234567", "cool_session")
        self.db.set_account_flood(acc.id, utcnow() + timedelta(hours=1), "cooldown")
        created: list[_Client] = []

        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            await self.pool.connect_account(self.db.get_account(acc.id))
        self.assertEqual(self.db.get_account(acc.id).status, "cooldown")
        await self.pool.close()  # simulate a process restart releasing its session lock

        self.db.set_account_flood(acc.id, utcnow() - timedelta(seconds=1), "cooldown")
        restarted = AccountPool(self.db)
        with patch("app.account_manager.TelegramClient", side_effect=factory):
            await restarted.connect_account(self.db.get_account(acc.id))
        self.assertEqual(self.db.get_account(acc.id).status, "active")

    async def test_auth_error_invalidates_account_and_drops_client(self):
        acc = self.db.add_account("+989121234567", "auth_session")
        client = _Client()
        client.connected = True
        self.pool.clients[acc.id] = client
        self.db.set_account_status(acc.id, "active")

        self.assertFalse(await self.pool.handle_auth_error(acc.id, RuntimeError("boom")))
        self.assertIn(acc.id, self.pool.clients)

        revoked = errors.AuthKeyUnregisteredError(request=SimpleNamespace())
        self.assertTrue(await self.pool.handle_auth_error(acc.id, revoked))
        self.assertNotIn(acc.id, self.pool.clients)
        self.assertEqual(client.disconnected, 1)
        self.assertEqual(self.db.get_account(acc.id).status, "disconnected")
        self.assertIsNone(self.pool.client(acc.id))

    async def test_close_disconnects_registered_and_pending_clients(self):
        active = _Client()
        active.connected = True
        partial = _Client()
        self.pool.clients[1] = active
        self.pool._pending[id(partial)] = partial
        await self.pool.close()
        self.assertEqual(active.disconnected, 1)
        self.assertEqual(partial.disconnected, 1)
        self.assertEqual(self.pool.clients, {})
        self.assertEqual(self.pool._pending, {})

    async def test_migrator_marks_account_disconnected_on_revoked_session(self):
        acc = self.db.add_account("+989121234567", "mig_auth_session")
        self.db.upsert_chat(-100777, title="Target", username="tgt", kind="target")
        source = self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        self.db.record_consent(42, "unit-test fixture")
        self.db.record_event(42, source.id, 1, utcnow(), acc.id, MemberRecord(user_id=42, first_name="U"))

        class RevokedClient(_Client):
            async def get_entity(self, entity_id):
                return SimpleNamespace(id=entity_id, title="Target", username="tgt")

            async def __call__(self, request):
                raise errors.AuthKeyUnregisteredError(request=SimpleNamespace())

        client = RevokedClient()
        client.connected = True
        self.pool.clients[acc.id] = client
        self.db.set_account_status(acc.id, "active")
        limiter = RateLimiter()
        mig = Migrator(self.db, self.pool, limiter)
        with (
            patch.object(settings, "enable_real_actions", True),
            patch.object(settings, "add_delay_seconds", 0),
            patch.object(settings, "per_account_add_delay_seconds", 0),
            patch.object(settings, "jitter_seconds", 0),
            patch.object(AccountPool, "check_admin", new=AsyncMock(return_value=True)),
            patch("app.migrator.asyncio.sleep", new=AsyncMock()),
        ):
            job_id = mig.create_job(resume_existing=False)
            summary = await mig.run_job(job_id)

        self.assertEqual(self.db.get_account(acc.id).status, "disconnected")
        self.assertEqual(client.disconnected, 1)
        self.assertNotIn(acc.id, self.pool.clients)
        self.assertNotEqual(summary["status"], "completed")


if __name__ == "__main__":
    unittest.main()
