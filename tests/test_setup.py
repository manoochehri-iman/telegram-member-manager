"""Tests for the guided first-run setup wizard."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec, patch

from aiogram import types

from app.setup_wizard import (
    SetupWizard,
    WizardIO,
    apply_settings,
    update_env_file,
)
from app.bot import AdminMiddleware


class FakeIO(WizardIO):
    def __init__(self, answers: list[str], lang: str = "en") -> None:
        super().__init__(lang=lang)
        self.answers = list(answers)
        self.written: list[str] = []
        self.keys: list[str] = []

    def say(self, key: str, **kwargs: object) -> None:
        from app.i18n import t

        self.keys.append(key)
        self.written.append(t(self.lang, key, **kwargs))

    def ask(self, key: str, *, hidden: bool = False, **kwargs: object) -> str:
        from app.i18n import t

        self.keys.append(key)
        self.written.append(t(self.lang, key, **kwargs))
        return self.answers.pop(0) if self.answers else ""


class SetupTests(unittest.TestCase):
    def test_update_env_file_preserves_comments_and_merges(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("# comment\nAPI_ID=111\nOLD_KEY=keep\n", encoding="utf-8")
            update_env_file(path, {"API_ID": "222", "BOT_TOKEN": "123:abc"})
            text = path.read_text(encoding="utf-8")
            self.assertIn("# comment", text)
            self.assertIn("OLD_KEY=keep", text)
            self.assertIn("API_ID=222", text)
            self.assertNotIn("API_ID=111", text)
            self.assertIn("BOT_TOKEN=123:abc", text)

    def test_validators(self):
        self.assertTrue(SetupWizard._validate_api_id("2040")[0])
        self.assertFalse(SetupWizard._validate_api_id("abc")[0])
        self.assertTrue(SetupWizard._validate_api_hash("a" * 32)[0])
        self.assertFalse(SetupWizard._validate_api_hash("short")[0])
        self.assertTrue(SetupWizard._validate_bot_token("123456789:" + "A" * 35)[0])
        self.assertFalse(SetupWizard._validate_bot_token("not-a-token")[0])
        self.assertEqual(SetupWizard._validate_admin_ids("123, 456"), (True, "123,456"))
        self.assertFalse(SetupWizard._validate_admin_ids("abc")[0])

    def test_apply_settings_updates_runtime_values(self):
        from app.config import settings

        old = (settings.api_id, settings.api_hash, settings.bot_token, settings.admin_ids)
        try:
            apply_settings({
                "API_ID": "9999",
                "API_HASH": "b" * 32,
                "BOT_TOKEN": "123456789:" + "B" * 35,
                "ADMIN_IDS": "11,22",
            })
            self.assertEqual(settings.api_id, 9999)
            self.assertEqual(settings.admin_ids, [11, 22])
        finally:
            settings.api_id, settings.api_hash, settings.bot_token, settings.admin_ids = old


class SetupFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_wizard_writes_env_and_stays_in_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("ENABLE_REAL_ACTIONS=false\n", encoding="utf-8")

            rt = SimpleNamespace(
                db=SimpleNamespace(
                    list_accounts=lambda: [SimpleNamespace(id=1)],
                    list_chats=lambda kind=None: [SimpleNamespace(id=1)] if kind == "source" else [],
                    member_stats=lambda: {"total": 3},
                ),
                pool=SimpleNamespace(login=AsyncMock()),
                orch=SimpleNamespace(
                    add_source=AsyncMock(return_value="✅ منبع اضافه شد"),
                    set_target=AsyncMock(return_value="🎯 مقصد تنظیم شد"),
                    collector=SimpleNamespace(collect_all=AsyncMock(return_value=[{"new_events": 7}])),
                ),
            )
            io = FakeIO([
                "2040", "c" * 32, "123456789:" + "C" * 35, "111222333",
                "1234567890",  # source
                "9876543210",  # target
            ])
            wizard = SetupWizard(io, rt)
            wizard.env_path = env_path
            from app.config import settings

            old = (settings.api_id, settings.api_hash, settings.bot_token, settings.admin_ids)
            try:
                settings.api_id, settings.api_hash = 0, ""
                settings.bot_token, settings.admin_ids = "", []
                with patch("app.setup_wizard.verify_bot_token", AsyncMock(return_value=(True, "my_bot"))):
                    code = await wizard.run()
                self.assertEqual(code, 0)
                text = env_path.read_text(encoding="utf-8")
                self.assertIn("API_ID=2040", text)
                self.assertIn("API_HASH=" + "c" * 32, text)
                self.assertIn("ADMIN_IDS=111222333", text)
                self.assertIn("ENABLE_REAL_ACTIONS=false", text)
                self.assertNotIn("ENABLE_REAL_ACTIONS=true", text)
                rt.orch.add_source.assert_awaited_once_with("1234567890")
                rt.orch.set_target.assert_awaited_once_with("9876543210")
                # Secrets must never be echoed into wizard output.
                joined = "\n".join(io.written)
                self.assertNotIn("c" * 32, joined)
                self.assertNotIn("123456789:" + "C" * 35, joined)
            finally:
                settings.api_id, settings.api_hash, settings.bot_token, settings.admin_ids = old

    async def test_unverified_bot_token_is_not_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("ENABLE_REAL_ACTIONS=false\n", encoding="utf-8")
            rt = SimpleNamespace(
                db=SimpleNamespace(list_accounts=lambda: []),
                pool=SimpleNamespace(),
                orch=SimpleNamespace(lang="en"),
            )
            io = FakeIO(["2040", "c" * 32, "123456789:" + "C" * 35])
            wizard = SetupWizard(io, rt)
            wizard.env_path = env_path
            from app.config import settings

            old = (settings.api_id, settings.api_hash, settings.bot_token, settings.admin_ids)
            try:
                settings.api_id, settings.api_hash = 0, ""
                settings.bot_token, settings.admin_ids = "", []
                with patch("app.setup_wizard.verify_bot_token", AsyncMock(return_value=(False, "Unauthorized"))):
                    with self.assertRaises(RuntimeError):
                        await wizard.run()
                text = env_path.read_text(encoding="utf-8")
                self.assertNotIn("BOT_TOKEN=", text)
                self.assertIn("ENABLE_REAL_ACTIONS=false", text)
            finally:
                settings.api_id, settings.api_hash, settings.bot_token, settings.admin_ids = old

    async def test_wizard_persian_language(self):
        io = FakeIO([], lang="fa")
        io.say("cancelled")
        self.assertEqual(io.written[-1], "لغو شد.")
        io.say("admin_denied")
        self.assertIn("مجوز", io.written[-1])


class AdminMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocks_unauthorized_callback(self):
        from app.config import settings

        handler = AsyncMock()
        cq = create_autospec(types.CallbackQuery, instance=True)
        cq.answer = AsyncMock()
        db = SimpleNamespace(get_flag=lambda key, default=None: default)
        with patch.object(settings, "admin_ids", [100]):
            result = await AdminMiddleware(db)(handler, cq, {"event_from_user": SimpleNamespace(id=999)})
        self.assertIsNone(result)
        handler.assert_not_awaited()
        cq.answer.assert_awaited_once()
        self.assertTrue(cq.answer.await_args.kwargs.get("show_alert"))


if __name__ == "__main__":
    unittest.main()
