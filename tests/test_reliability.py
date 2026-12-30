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

from app.account_manager import AccountPool
from app.collector import Collector
from app.db import Database
from app.models import iso, utcnow


class _Client:
    def __init__(self, messages=None, flood_after_first=False):
        self.messages = messages or []
        self.flood_after_first = flood_after_first
        self.min_ids: list[int | None] = []
        self._self_id = 999

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Fake Chat", username="fakechat")

    def iter_messages(self, entity, min_id=None, limit=None):
        self.min_ids.append(min_id)
        flood_now = self.flood_after_first
        self.flood_after_first = False

        async def gen():
            yielded = 0
            for m in self.messages:
                if min_id is not None and m.id <= min_id:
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

    async def test_collector_advances_cursor_and_records_flood_on_retry(self):
        client = _Client(messages=[_msg(42, 105), _msg(43, 106)], flood_after_first=True)
        self.pool.clients[self.acc.id] = client
        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        chat = self.db.get_chat(-100123)
        collector = Collector(self.db, self.pool)

        with patch("app.collector.asyncio.sleep", return_value=None):
            summary = await collector.collect_chat(chat, self.acc, lookback_days=30)

        self.assertEqual(client.min_ids, [0, 105])
        self.assertEqual(summary["new_events"], 2)
        self.assertEqual(summary["cursor"], 106)
        self.assertEqual(self.db.get_account(self.acc.id).status, "cooldown")


if __name__ == "__main__":
    unittest.main()
