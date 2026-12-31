"""Regression tests for audit124 bot long-message splitting."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec, patch

from aiogram import types

from app.account_manager import AccountPool
from app.bot import ControlBot, MAX_MESSAGE_LEN, split_message
from app.config import settings
from app.db import Database
from app.orchestrator import Orchestrator
from app.rate_limiter import RateLimiter


class SplitMessageTests(unittest.TestCase):
    def test_short_and_empty_messages_are_unchanged(self):
        self.assertEqual(split_message("hello"), ["hello"])
        self.assertEqual(split_message(""), [""])
        self.assertEqual(split_message("x" * 4096), ["x" * 4096])

    def test_non_positive_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            split_message("abc", 0)
        with self.assertRaises(ValueError):
            split_message("abc", -1)

    def test_long_multiline_text_splits_on_line_boundaries(self):
        lines = [f"line-{i:04d} " + "y" * 40 for i in range(300)]
        text = "\n".join(lines)
        chunks = split_message(text, 500)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(0 < len(c) <= 500 for c in chunks))
        self.assertEqual("\n".join(chunks), text)

    def test_single_overlong_line_is_hard_split(self):
        text = "a" * 250 + "\n" + "b" * 1200 + "\n" + "z" * 30
        chunks = split_message(text, 500)
        self.assertTrue(all(0 < len(c) <= 500 for c in chunks))
        self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", ""))
        self.assertTrue(chunks[-1].endswith("z" * 30))


class BotLongMessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "bot.db"))
        self.pool = AccountPool(self.db)
        self.orch = Orchestrator(self.db, self.pool, RateLimiter())
        self.fake_bot = SimpleNamespace(
            send_message=AsyncMock(), set_my_commands=AsyncMock(), session=SimpleNamespace(close=AsyncMock())
        )
        p1 = patch("app.bot.Bot", return_value=self.fake_bot)
        p2 = patch.object(settings, "admin_ids", [1001])
        p3 = patch.object(settings, "bot_token", "123456789:" + "A" * 35)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)
        self.db.set_flag("lang:1001", "en")
        self.control = ControlBot(self.db, self.pool, self.orch)

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    def _message_handler(self, name: str):
        return next(h.callback for h in self.control.dp.message.handlers if h.callback.__name__ == name)

    async def test_accounts_command_splits_output_under_telegram_limit(self):
        for i in range(180):
            self.db.add_account(f"+98912{i:07d}", f"session_{i}")
        msg = SimpleNamespace(from_user=SimpleNamespace(id=1001), answer=AsyncMock())
        await self._message_handler("cmd_accounts")(msg)
        sent = [call.args[0] for call in msg.answer.await_args_list]
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(0 < len(chunk) <= MAX_MESSAGE_LEN for chunk in sent))
        joined = "\n".join(sent)
        # Each account row appears exactly once across chunks.
        for i in (0, 89, 179):
            self.assertEqual(joined.count(f"#{i + 1} "), 1)

    def _callback_handler(self, name: str):
        return next(h.callback for h in self.control.dp.callback_query.handlers if h.callback.__name__ == name)

    def _fake_callback(self, data: str):
        cq = create_autospec(types.CallbackQuery, instance=True)
        cq.from_user = SimpleNamespace(id=1001)
        cq.data = data
        cq.answer = AsyncMock()
        cq.message = SimpleNamespace(answer=AsyncMock())
        return cq

    async def test_double_click_on_setup_collect_runs_collection_once(self):
        self.db.upsert_chat(-100123, title="Source", username="src", kind="source")
        self.db.authorize_collection(-100123, "unit-test fixture")
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_collect(*_args, **_kwargs):
            started.set()
            await release.wait()
            return [{"new_events": 2}]

        with patch.object(self.control.orch.collector, "collect_all", side_effect=slow_collect) as collect_mock:
            handler = self._callback_handler("cb_setup")
            first_cq = self._fake_callback("setup:collect")
            second_cq = self._fake_callback("setup:collect")
            first = asyncio.create_task(handler(first_cq))
            await started.wait()
            await handler(second_cq)
            release.set()
            await first

        self.assertEqual(collect_mock.await_count, 1)
        second_text = second_cq.message.answer.await_args.args[0]
        warning = "⚠️ An operation is already running"
        self.assertIn(warning, second_text)
        first_text = first_cq.message.answer.await_args.args[0]
        self.assertIn("2 new events", first_text)

    async def test_unknown_or_expired_setup_callback_gets_controlled_answer(self):
        handler = self._callback_handler("cb_setup")
        cq = self._fake_callback("setup:expired_button")
        await handler(cq)
        cq.answer.assert_awaited_once()
        cq.message.answer.assert_awaited_once()
        self.assertIn("Guide closed", cq.message.answer.await_args.args[0])

    async def test_repeated_addsource_command_is_rejected_while_first_runs(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_add(*_args, **_kwargs):
            started.set()
            await release.wait()
            return "✅ Source added"

        with patch.object(self.control.orch, "add_source", side_effect=slow_add) as add_mock:
            handler = self._message_handler("cmd_add_source")
            command = SimpleNamespace(args="@src")
            first_msg = SimpleNamespace(from_user=SimpleNamespace(id=1001), answer=AsyncMock())
            second_msg = SimpleNamespace(from_user=SimpleNamespace(id=1001), answer=AsyncMock())
            first = asyncio.create_task(handler(first_msg, command))
            await started.wait()
            await handler(second_msg, command)
            release.set()
            await first

        self.assertEqual(add_mock.await_count, 1)
        warn_texts = [c.args[0] for c in second_msg.answer.await_args_list]
        self.assertTrue(any("⚠️" in text and "already running" in text for text in warn_texts))

    async def test_notify_send_failure_does_not_raise(self):
        self.fake_bot.send_message.side_effect = RuntimeError("telegram unavailable")
        await self.orch.notify("job finished")
        self.fake_bot.send_message.assert_awaited_once()

    async def test_notify_splits_long_orchestrator_messages(self):
        self.assertIsNotNone(self.orch.notify)
        text = "\n".join(f"row-{i:04d} " + "q" * 60 for i in range(150))
        await self.orch.notify(text)
        sent = [call.args[1] for call in self.fake_bot.send_message.await_args_list]
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(0 < len(chunk) <= MAX_MESSAGE_LEN for chunk in sent))
        self.assertEqual("\n".join(sent), text)
        self.assertTrue(all(call.args[0] == 1001 for call in self.fake_bot.send_message.await_args_list))


if __name__ == "__main__":
    unittest.main()
