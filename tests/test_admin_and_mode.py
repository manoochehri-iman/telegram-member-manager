"""Regression tests for admin guard, setup DRY-RUN, concurrency and .env precedence."""

from __future__ import annotations

import asyncio
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.account_manager import AccountPool
from app.bot import AdminMiddleware
from app.config import Settings, settings
from app.db import Database
from app.orchestrator import Orchestrator
from app.safety import set_live_mode
from app.setup_wizard import SetupWizard, WizardIO


class AdminGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "guard.db"))

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_middleware_denies_all_when_admin_ids_empty(self):
        mw = AdminMiddleware(self.db)
        answers = []

        class FakeMessage:
            async def answer(self, text, **kwargs):
                answers.append(text)

        class FakeUser:
            id = 12345

        handler_called = []

        async def handler(event, data):
            handler_called.append(True)

        with patch.object(settings, "admin_ids", []), patch("app.bot.types.Message", FakeMessage):
            result = await mw(handler, FakeMessage(), {"event_from_user": FakeUser()})
        self.assertIsNone(result)
        self.assertEqual(handler_called, [])
        self.assertEqual(len(answers), 1)

    async def test_middleware_allows_configured_admin(self):
        mw = AdminMiddleware(self.db)
        called = []

        async def handler(event, data):
            called.append(True)

        with patch.object(settings, "admin_ids", [12345]):
            result = await mw(handler, SimpleNamespace(), {"event_from_user": SimpleNamespace(id=12345)})
        self.assertEqual(called, [True])
        self.assertEqual(result, None)


class ModeAndWizardTests(unittest.IsolatedAsyncioTestCase):
    def test_dotenv_wins_over_stale_shell_environment(self):
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_text("ENABLE_REAL_ACTIONS=false\n", encoding="utf-8")
            with patch.dict(os.environ, {"ENABLE_REAL_ACTIONS": "true"}):
                cfg = Settings(_env_file=env)
            self.assertFalse(cfg.enable_real_actions)

    def test_set_live_mode_preserves_crlf_and_comments(self):
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_bytes(b"# keep me\r\nENABLE_REAL_ACTIONS=false\r\nAPI_ID=2040\r\n")
            with patch.object(settings, "enable_real_actions", False):
                set_live_mode(True, env_path=env)
                self.assertTrue(settings.enable_real_actions)
                set_live_mode(False, env_path=env)
            data = env.read_bytes()
            self.assertIn(b"# keep me\r\n", data)
            self.assertIn(b"ENABLE_REAL_ACTIONS=false\r\n", data)
            self.assertIn(b"API_ID=2040\r\n", data)

    async def test_wizard_forces_dry_run_even_when_env_was_live(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(str(Path(td) / "wiz.db"))
            db.add_account("+989121234567", "wiz_session")
            env = Path(td) / ".env"
            env.write_text("ENABLE_REAL_ACTIONS=true\n", encoding="utf-8")
            pool = AccountPool(db)
            from app.rate_limiter import RateLimiter

            rt = SimpleNamespace(db=db, pool=pool, orch=Orchestrator(db, pool, RateLimiter()))
            pool.clients = {}
            wizard = SetupWizard(WizardIO(lang="en", stdin=io.StringIO("\n\n\n"), stdout=io.StringIO()), rt)
            wizard.env_path = env
            with patch.object(settings, "enable_real_actions", True), patch.object(
                AccountPool, "load_all", new=AsyncMock(return_value=0)
            ):
                code = await wizard.run()
            self.assertEqual(code, 0)
            self.assertIn("ENABLE_REAL_ACTIONS=false", env.read_text(encoding="utf-8"))
            self.assertFalse(settings.enable_real_actions)

    async def test_state_changing_commands_reject_while_pipeline_runs(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(str(Path(td) / "busy.db"))
            orch = Orchestrator(db, None, None)  # type: ignore[arg-type]
            orch.active_task = asyncio.create_task(asyncio.sleep(10))
            try:
                with self.assertRaises(RuntimeError) as ctx1:
                    await orch.add_source("@some_source")
                self.assertIn("running", str(ctx1.exception).lower())
                with self.assertRaises(RuntimeError) as ctx2:
                    await orch.set_target("@some_target")
                self.assertIn("running", str(ctx2.exception).lower())
            finally:
                orch.active_task.cancel()
                try:
                    await orch.active_task
                except asyncio.CancelledError:
                    pass


if __name__ == "__main__":
    unittest.main()
