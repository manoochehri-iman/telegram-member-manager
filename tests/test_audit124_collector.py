"""Regression test for collector scan cursor position and ordering."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from telethon.tl.types import PeerUser

from app.account_manager import AccountPool
from app.collector import Collector
from app.db import Database


class _DescClient:
    def __init__(self, messages):
        self.messages = messages
        self.max_ids: list[int | None] = []
        self._self_id = 999

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Source")

    def iter_messages(self, entity, max_id=None, limit=None):
        self.max_ids.append(max_id)
        ordered = sorted(self.messages, key=lambda m: -m.id)

        async def gen():
            yielded = 0
            for m in ordered:
                if max_id is not None and m.id >= max_id:
                    continue
                if limit is not None and yielded >= limit:
                    break
                yielded += 1
                yield m

        return gen()


def _msg(uid: int, mid: int):
    async def get_sender():
        return SimpleNamespace(id=uid, username=f"u{uid}", first_name="U", bot=False)

    return SimpleNamespace(
        id=mid, date=datetime.now(timezone.utc), sender_id=uid,
        from_id=PeerUser(user_id=uid), action=None, get_sender=get_sender,
    )


class CollectorCursorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "cursor.db"))
        self.pool = AccountPool(self.db)
        self.acc = self.db.add_account("+989121234567", "cursor_session")
        self.db.set_account_status(self.acc.id, "active")
        self.db.upsert_chat(-100123, title="Source", kind="source")

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_cursor_advances_through_older_history_without_duplicates(self):
        client = _DescClient([_msg(40 + i, 101 + i) for i in range(5)])
        self.pool.clients[self.acc.id] = client
        collector = Collector(self.db, self.pool)

        cursors = []
        for _ in range(4):
            res = await collector.collect_chat(
                self.db.get_chat(-100123), self.acc, lookback_days=30, max_messages=2
            )
            cursors.append((res["scanned"], res["cursor"]))

        self.assertEqual(client.max_ids, [None, 104, 102, 101])
        self.assertEqual(cursors, [(2, 104), (2, 102), (1, 101), (0, 101)])
        self.assertEqual(self.db.member_stats()["events"], 5)

    async def test_stop_mid_batch_persists_oldest_processed_cursor(self):
        client = _DescClient([_msg(40 + i, 101 + i) for i in range(5)])
        self.pool.clients[self.acc.id] = client
        collector = Collector(self.db, self.pool)
        self.db.set_flag("stop", "1")
        res = await collector.collect_chat(
            self.db.get_chat(-100123), self.acc, lookback_days=30, max_messages=5
        )
        self.assertEqual(res["scanned"], 0)
        self.assertEqual(res["cursor"], 0)
        self.db.set_flag("stop", "0")

        # Simulate an abrupt stop after the first message of a batch.
        original = self.db.record_event
        calls = 0

        def record_once(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.db.set_flag("stop", "1")
            return original(*args, **kwargs)

        self.db.record_event = record_once
        res = await collector.collect_chat(
            self.db.get_chat(-100123), self.acc, lookback_days=30, max_messages=5
        )
        self.assertEqual(res["cursor"], 104)
        self.assertEqual(self.db.member_stats()["events"], 2)
        self.assertEqual(
            self.db.get_chat(-100123).scan_cursor_id, 104
        )


if __name__ == "__main__":
    unittest.main()
