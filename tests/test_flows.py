"""End-to-end flow tests with lightweight Telethon fakes (no network)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon import errors
from telethon.tl.types import PeerChannel, PeerUser

from app.account_manager import AccountPool
from app.collector import Collector
from app.config import settings
from app.db import Database
from app.models import MemberRecord
from app.migrator import Migrator, _resolve_input_user
from app.orchestrator import Orchestrator
from app.rate_limiter import RateLimiter


class FakeClient:
    def __init__(self, messages=None, add_error=None):
        self._self_id = 999
        self.messages = messages or []
        self.add_error = add_error
        self.added = []
        self.calls = 0
        self.last_request = None

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Fake Chat", username="fakechat")

    async def __call__(self, request):
        self.last_request = request
        self.calls += 1
        if self.add_error:
            raise self.add_error
        self.added.append(request.user_id)
        return SimpleNamespace()

    def iter_messages(self, entity, max_id=None, limit=None):
        async def gen():
            for m in self.messages:
                if max_id is not None and m.id >= max_id:
                    continue
                if limit is not None and limit <= 0:
                    break
                yield m
        return gen()


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "flow.db"))
        self.pool = AccountPool(self.db)
        self.limiter = RateLimiter()
        self.acc = self.db.add_account("+989121234567", "test_session")
        self.db.set_account_status(self.acc.id, "active")
        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        self.db.authorize_collection(-100123, "unit-test fixture")
        self.db.upsert_chat(-100999, title="Target", username="tgt", kind="target")
        self.chat = self.db.get_chat(-100123)
        self.patches = [
            patch.object(AccountPool, "check_admin", new=AsyncMock(return_value=True)),
            patch.object(settings, "jitter_seconds", 0),
            patch.object(settings, "add_delay_seconds", 0),
            patch.object(settings, "per_account_add_delay_seconds", 0),
            patch.object(settings, "join_delay_seconds", 0),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _msg(self, uid, mid, date=None, bot=False, channel=False, service=False):
        async def get_sender():
            return SimpleNamespace(id=uid, username=f"u{uid}", first_name="User", bot=bot)
        return SimpleNamespace(
            id=mid,
            date=date or datetime.now(timezone.utc),
            sender_id=uid,
            from_id=PeerChannel(channel_id=-100123) if channel else PeerUser(user_id=uid),
            action=SimpleNamespace() if service else None,
            get_sender=get_sender,
        )

    def _consent(self, *uids: int) -> None:
        for uid in uids:
            self.db.record_consent(uid, "unit-test fixture")

    async def test_collector_filters_and_incremental_cursor(self):
        self._consent(1, 5)
        recent = datetime.now(timezone.utc)
        old = recent - timedelta(days=60)
        client = FakeClient(messages=[
            self._msg(1, 105, recent),               # active real user
            self._msg(1, 104, recent),               # same user again
            self._msg(2, 103, recent, bot=True),     # bot -> skipped
            self._msg(-100123, 102, recent, channel=True),  # channel post -> skipped
            self._msg(3, 101, recent, service=True), # service msg -> skipped
            self._msg(4, 100, old),                  # outside lookback -> skipped
            self._msg(999, 99, recent),              # own account -> skipped
        ])
        self.pool.clients[self.acc.id] = client
        collector = Collector(self.db, self.pool)

        summary1 = await collector.collect_chat(self.chat, self.acc, lookback_days=30)
        self.assertEqual(summary1["unique_users"], 1)
        self.assertEqual(summary1["new_events"], 2)
        self.assertEqual(summary1["cursor"], 101)  # oldest scanned within lookback
        self.assertEqual(self.db.member_stats()["total"], 1)

        # Second scan continues through older history; previously seen messages
        # are excluded by the persisted cursor and never processed twice.
        client.messages = [self._msg(5, 100, recent), self._msg(1, 99, recent)]
        summary2 = await collector.collect_chat(self.db.get_chat(-100123), self.acc, lookback_days=30)
        self.assertEqual(summary2["new_events"], 2)
        self.assertEqual(summary2["cursor"], 99)
        self.assertEqual(self.db.member_stats()["events"], 4)

        summary3 = await collector.collect_chat(self.db.get_chat(-100123), self.acc, lookback_days=30)
        self.assertEqual(summary3["new_events"], 0)
        self.assertEqual(summary3["cursor"], 99)

    async def test_migrator_dry_run_then_real(self):
        for uid in (10, 11, 12):
            self._consent(uid)
            self.db.record_event(uid, self.chat.id, uid, datetime.now(timezone.utc), self.acc.id,
                                 MemberRecord(user_id=uid, first_name="U"))
        client = FakeClient()
        self.pool.clients[self.acc.id] = client
        mig = Migrator(self.db, self.pool, self.limiter)

        with patch.object(settings, "enable_real_actions", False):
            job_id = mig.create_job()
            res = await mig.run_job(job_id)
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["would_add"], 3)
            self.assertEqual(client.calls, 0)

        with patch.object(settings, "enable_real_actions", True):
            # Dry-run job marked all items skipped; create a fresh one.
            job_id2 = mig.create_job(resume_existing=False)
            res2 = await mig.run_job(job_id2)
            self.assertEqual(res2["status"], "completed")
            self.assertEqual(res2["done"], 3)
            self.assertEqual(len(client.added), 3)

    async def test_migrator_error_handling(self):
        self._consent(20, 21)
        self.db.record_event(20, self.chat.id, 1, datetime.now(timezone.utc), self.acc.id,
                             MemberRecord(user_id=20, first_name="U"))
        mig = Migrator(self.db, self.pool, self.limiter)

        client = FakeClient(add_error=errors.UserPrivacyRestrictedError(request=None))
        self.pool.clients[self.acc.id] = client
        with patch.object(settings, "enable_real_actions", True):
            job_id = mig.create_job(resume_existing=False)
            res = await mig.run_job(job_id)
            self.assertEqual(res["skipped"], 1)
            self.assertEqual(self.db.list_members(include_excluded=True)[0].is_bot, False)
            with self.db.connect() as conn:
                excluded = conn.execute("SELECT excluded FROM members WHERE user_id=20").fetchone()["excluded"]
            self.assertEqual(excluded, 1)

        # 20 was excluded permanently; add another member for the chat-level error test.
        self.db.record_event(21, self.chat.id, 2, datetime.now(timezone.utc), self.acc.id,
                             MemberRecord(user_id=21, first_name="U2"))
        client.add_error = errors.ChatAdminRequiredError(request=None)
        with patch.object(settings, "enable_real_actions", True):
            job_id2 = mig.create_job(resume_existing=False)
            res2 = await mig.run_job(job_id2)
            self.assertEqual(res2["status"], "failed")
            self.assertIn("ChatAdminRequiredError", res2["error"])

    async def test_resolve_input_user_falls_back_to_get_users(self):
        class Client:
            async def get_input_entity(self, user_id):
                raise ValueError("empty entity cache")

            async def __call__(self, request):
                return [SimpleNamespace(id=request.id[0].user_id, access_hash=4242)]

        resolved = await _resolve_input_user(Client(), 30)
        self.assertEqual(resolved.user_id, 30)
        self.assertEqual(resolved.access_hash, 4242)

    async def test_migrator_resolves_input_user_for_channel_targets(self):
        from telethon.tl.types import Channel, ChatPhotoEmpty, InputUser

        self._consent(31)
        self.db.record_event(31, self.chat.id, 11, datetime.now(timezone.utc), self.acc.id,
                             MemberRecord(user_id=31, first_name="U"))
        channel = Channel(
            id=-100999, title="Target", photo=ChatPhotoEmpty(),
            date=datetime.now(timezone.utc), access_hash=77,
        )

        class Client:
            async def get_input_entity(self, user_id):
                raise ValueError("empty entity cache")

            async def get_entity(self, entity_id):
                return channel

            def is_connected(self):
                return True

            async def __call__(self, request):
                self.last_request = request
                if hasattr(request, "id"):  # users.getUsers
                    return [SimpleNamespace(id=request.id[0].user_id, access_hash=4242)]
                return SimpleNamespace()

        client = Client()
        self.pool.clients[self.acc.id] = client
        mig = Migrator(self.db, self.pool, self.limiter)
        with patch.object(settings, "enable_real_actions", True):
            job_id = mig.create_job(resume_existing=False)
            res = await mig.run_job(job_id)
        self.assertEqual(res["done"], 1)
        self.assertIsInstance(client.last_request.users[0], InputUser)
        self.assertEqual(client.last_request.users[0].access_hash, 4242)

    async def test_migrator_uses_integer_chat_id_and_stops_failed_items(self):
        self._consent(30)
        self.db.record_event(30, self.chat.id, 10, datetime.now(timezone.utc), self.acc.id,
                             MemberRecord(user_id=30, first_name="U"))
        client = FakeClient()
        self.pool.clients[self.acc.id] = client
        mig = Migrator(self.db, self.pool, self.limiter)
        with patch.object(settings, "enable_real_actions", True):
            job_id = mig.create_job(resume_existing=False)
            res = await mig.run_job(job_id)
        self.assertEqual(res["done"], 1)
        self.assertIsInstance(client.last_request.chat_id, int)
        self.assertEqual(client.last_request.user_id.user_id, 30)

        # Terminal 'failed' items must never be picked again by the worker.
        item = self.db.next_job_item(job_id, datetime.now(timezone.utc))
        if item:
            self.db.finish_job_item(item["id"], "failed", "boom")
        self.assertIsNone(self.db.next_job_item(job_id, datetime.now(timezone.utc)))

    async def test_pending_source_in_dry_run(self):
        orch = Orchestrator(self.db, self.pool, self.limiter)
        with patch.object(settings, "enable_real_actions", False):
            msg = await orch.add_source("https://t.me/+AbCdEfGhIjKlMnOp")
            self.assertIn("Source registered", msg)
            orch.lang = "fa"
            msg_fa = await orch.add_source("https://t.me/+AbCdEfGhIjKlMnOp")
            self.assertIn("ثبت شد", msg_fa)
        pending = self.db.list_pending_chats()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["kind"], "source")


if __name__ == "__main__":
    unittest.main()
