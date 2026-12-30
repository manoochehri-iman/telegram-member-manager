"""Regression tests for cross-process Telethon session locking."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.account_manager import AccountPool
from app.db import Database
from app.session_lock import SessionInUseError, SessionLock


class _Client:
    def __init__(self, authorized: bool = True) -> None:
        self.phone = "+989121234567"
        self.session = None
        self.connected = False
        self.disconnected = 0
        self.authorized = authorized
        self.start_error: Exception | None = None

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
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


class SessionLockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "lock.db"))
        self.sessions = Path(self.tmp.name) / "sessions"
        for target, value in (
            ("app.account_manager.settings.session_dir", str(self.sessions)),
        ):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        perm = patch("app.account_manager.restrict_private_dir")
        perm.start()
        self.addCleanup(perm.stop)
        self.pools: list[AccountPool] = []

    async def asyncTearDown(self) -> None:
        for pool in self.pools:
            await pool.close()
        self.tmp.cleanup()

    def _pool(self) -> AccountPool:
        pool = AccountPool(self.db)
        self.pools.append(pool)
        return pool

    @staticmethod
    def _factory(created: list[_Client]):
        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            created.append(client)
            return client

        return factory

    async def test_second_pool_cannot_share_a_connected_session(self) -> None:
        acc = self.db.add_account("+989121234567", "shared_session")
        first, second = self._pool(), self._pool()
        created: list[_Client] = []
        with patch("app.account_manager.TelegramClient", side_effect=self._factory(created)):
            self.assertIsNotNone(await first.connect_account(acc))
            self.db.set_account_status(acc.id, "active")
            self.assertIsNone(await second.connect_account(acc))
        self.assertEqual(len(created), 1)
        self.assertEqual(self.db.get_account(acc.id).status, "active")  # not marked ERROR

        await first.close()
        third = self._pool()
        with patch("app.account_manager.TelegramClient", side_effect=self._factory(created)):
            self.assertIsNotNone(await third.connect_account(acc))
        self.assertEqual(len(created), 2)

    async def test_retry_after_second_pool_exits_releases_lock(self) -> None:
        acc = self.db.add_account("+989121234567", "retry_session")
        first, second = self._pool(), self._pool()
        created: list[_Client] = []
        with patch("app.account_manager.TelegramClient", side_effect=self._factory(created)):
            self.assertIsNotNone(await first.connect_account(acc))
            await first.close()
            self.assertIsNotNone(await second.connect_account(acc))

    async def test_cancelled_connect_releases_lock_for_next_pool(self) -> None:
        acc = self.db.add_account("+989121234567", "cancel_lock_session")
        first, second = self._pool(), self._pool()
        started, gate = asyncio.Event(), asyncio.Event()
        created: list[_Client] = []

        def factory(session, api_id, api_hash, **kwargs):
            client = _Client()
            if not created:
                async def connect() -> None:
                    started.set()
                    await gate.wait()
                    client.connected = True

                client.connect = connect  # type: ignore[method-assign]
            created.append(client)
            return client

        with patch("app.account_manager.TelegramClient", side_effect=factory):
            task = asyncio.create_task(first.connect_account(acc))
            await started.wait()
            self.assertEqual(len(first._session_locks), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(first._session_locks, {})
            self.assertIsNotNone(await second.connect_account(acc))

    async def test_auth_error_releases_session_lock(self) -> None:
        from telethon import errors

        acc = self.db.add_account("+989121234567", "auth_lock_session")
        first, second = self._pool(), self._pool()
        created: list[_Client] = []
        with patch("app.account_manager.TelegramClient", side_effect=self._factory(created)):
            self.assertIsNotNone(await first.connect_account(acc))
            self.assertIsNone(await second.connect_account(acc))
            revoked = errors.AuthKeyUnregisteredError(request=SimpleNamespace())
            self.assertTrue(await first.handle_auth_error(acc.id, revoked))
            self.assertIsNotNone(await second.connect_account(acc))

    async def test_login_refuses_session_held_by_other_pool(self) -> None:
        acc = self.db.add_account("+989121234567", "989121234567")
        first, second = self._pool(), self._pool()
        created: list[_Client] = []
        with patch("app.account_manager.TelegramClient", side_effect=self._factory(created)):
            self.assertIsNotNone(await first.connect_account(acc))
            with self.assertRaises(SessionInUseError):
                await second.login("+989121234567")
            self.assertEqual(len(created), 1)
            await first.close()
            self.assertEqual((await second.login("+989121234567")).id, acc.id)

    async def test_string_session_needs_no_file_lock(self) -> None:
        acc = self.db.add_account("+989121234567", "string_session", session_string="not-a-valid-session")
        pool = self._pool()
        with patch("app.account_manager.TelegramClient") as client_cls:
            self.assertIsNone(await pool.connect_account(acc))
        client_cls.assert_not_called()
        self.assertEqual(pool._session_locks, {})

    def test_lock_is_non_blocking_and_reentrant_for_same_object(self) -> None:
        path = str(self.sessions / "direct")
        lock = SessionLock(path)
        lock.acquire()
        try:
            other = SessionLock(path)
            with self.assertRaises(SessionInUseError):
                other.acquire()
        finally:
            lock.release()
        other = SessionLock(path)
        other.acquire()
        other.release()


if __name__ == "__main__":
    unittest.main()
