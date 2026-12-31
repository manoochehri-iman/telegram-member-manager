"""Regression tests for flood recovery and collector cursor advancement."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from telethon import errors
from telethon.tl.types import PeerUser

from app.account_manager import AccountPool, FloodStop
from app.collector import Collector
from app.db import Database
from app.models import iso, utcnow


class _Client:
    def __init__(self, messages=None, flood_after_first=False):
        self.messages = messages or []
        self.flood_after_first = flood_after_first
        self.max_ids: list[int | None] = []
        self._self_id = 999

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Fake Chat", username="fakechat")

    def iter_messages(self, entity, max_id=None, limit=None):
        self.max_ids.append(max_id)
        flood_now = self.flood_after_first
        self.flood_after_first = False

        async def gen():
            yielded = 0
            for m in self.messages:
                if max_id is not None and m.id >= max_id:
                    continue
                if limit is not None and limit <= 0:
                    break
                if flood_now and yielded >= 1:
                    raise errors.FloodWaitError(request=SimpleNamespace(), capture=1)
                yielded += 1
                yield m

        return gen()


def _msg(uid: int, mid: int):
    async def get_sender():
        return SimpleNamespace(id=uid, username=f"u{uid}", first_name="User", bot=False)

    return SimpleNamespace(
        id=mid, date=utcnow(), sender_id=uid, from_id=PeerUser(user_id=uid), action=None,
        get_sender=get_sender,
    )


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "rel.db"))
        self.pool = AccountPool(self.db)
        self.acc = self.db.add_account("+989121234567", "rel_session")
        self.db.set_account_status(self.acc.id, "active")
        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        self.db.authorize_collection(-100123, "unit-test fixture")
        for uid in (42, 43, 44):
            self.db.record_consent(uid, "unit-test fixture")
        self.pool.clients[self.acc.id] = _Client()

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_cooldown_account_recovers_after_flood_expires(self):
        self.pool.mark_flood(self.acc.id, 3600, peer_flood=True)
        self.assertIsNone(self.pool.pick("add"))
        self.assertIsNone(self.pool.pick("join"))

        with self.db.connect() as conn:
            conn.execute(
                "UPDATE accounts SET flood_until=? WHERE id=?",
                (iso(utcnow() - timedelta(seconds=1)), self.acc.id),
            )
        chosen = self.pool.pick("add")
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.id, self.acc.id)
        self.assertEqual(self.db.get_account(self.acc.id).status, "active")

    async def test_collector_stops_on_short_flood_wait_without_retry(self):
        # Telethon yields messages newest -> oldest.
        client = _Client(messages=[_msg(43, 106), _msg(42, 105)], flood_after_first=True)
        self.pool.clients[self.acc.id] = client
        chat = self.db.get_chat(-100123)
        collector = Collector(self.db, self.pool)

        with self.assertRaises(FloodStop) as ctx:
            await collector.collect_chat(chat, self.acc, lookback_days=30)

        self.assertIn("FloodWait", str(ctx.exception))
        # No retry and no account rotation: the scan is attempted exactly once.
        self.assertEqual(client.max_ids, [None])
        self.assertEqual(self.db.get_chat(-100123).scan_cursor_id, 106)
        self.assertEqual(self.db.member_stats()["events"], 1)
        self.assertEqual(self.db.get_account(self.acc.id).status, "cooldown")

    async def test_hourly_and_daily_quotas_survive_window_rollover(self):
        for _ in range(25):
            self.db.record_account_use(self.acc.id, is_add=True)
        acc = self.db.get_account(self.acc.id)
        self.assertEqual(acc.adds_last_hour, 25)
        self.assertEqual(acc.adds_today, 25)

        # Simulate both windows expiring; the next add must start fresh windows
        # and not keep resetting to 1 forever.
        stale = iso(utcnow() - timedelta(days=2))
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE accounts SET hour_window_start=?, day_window_start=? WHERE id=?",
                (stale, stale, self.acc.id),
            )
        self.db.record_account_use(self.acc.id, is_add=True)
        acc = self.db.get_account(self.acc.id)
        self.assertEqual(acc.adds_last_hour, 1)
        self.assertEqual(acc.adds_today, 1)
        self.assertNotEqual(acc.hour_window_start, stale)
        self.assertNotEqual(acc.day_window_start, stale)

        for _ in range(19):
            self.db.record_account_use(self.acc.id, is_add=True)
        acc = self.db.get_account(self.acc.id)
        self.assertEqual(acc.adds_last_hour, 20)

    async def test_source_cap_is_cumulative_across_scans(self):
        from app.config import settings

        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        chat = self.db.get_chat(-100123)
        collector = Collector(self.db, self.pool)
        client = _Client(messages=[_msg(42, 101), _msg(43, 102), _msg(44, 103)])
        self.pool.clients[self.acc.id] = client

        with patch.object(settings, "max_active_per_source", 2):
            first = await collector.collect_chat(chat, self.acc, lookback_days=30)
            self.assertEqual(first["new_events"], 2)
            self.assertEqual(self.db.active_member_count(chat.id), 2)
            # Cap already reached by previously stored members: no new scan at all.
            second = await collector.collect_chat(chat, self.acc, lookback_days=30)
            self.assertEqual(second["scanned"], 0)
            self.assertEqual(second["new_events"], 0)

    async def test_corrupt_window_timestamps_do_not_crash(self):
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE accounts SET hour_window_start='bad', day_window_start='bad' WHERE id=?",
                (self.acc.id,),
            )
        self.db.record_account_use(self.acc.id, is_add=True)
        self.assertEqual(self.db.get_account(self.acc.id).adds_last_hour, 1)


if __name__ == "__main__":
    unittest.main()
