"""Regression tests for audit124 CLI interrupt cleanup and job stop state."""

from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.account_manager import AccountPool
from app.cli import _shutdown, build_parser, run_async
from app.db import Database
from app.models import JobKind, JobStatus
from app.orchestrator import Orchestrator
from app.rate_limiter import RateLimiter


class CliInterruptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "cli.db"))
        self.pool = AccountPool(self.db)
        self.orch = Orchestrator(self.db, self.pool, RateLimiter())

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_shutdown_cancels_active_job_marks_stopped_and_closes_pool(self):
        job_id = self.db.create_job(JobKind.COLLECT, {}, status=JobStatus.RUNNING)
        self.orch.active_job_id = job_id
        blocker = asyncio.Event()

        async def blocking_collect(*_args, **_kwargs):
            await blocker.wait()
            return []

        with patch.object(self.orch.collector, "collect_all", side_effect=blocking_collect):
            self.orch.active_task = asyncio.create_task(self.orch._execute(job_id, JobKind.COLLECT))
            await asyncio.sleep(0.05)
            self.assertTrue(self.orch.is_running)

            rt = SimpleNamespace(orch=self.orch, stop=self.pool.close)
            await _shutdown(rt)

        self.assertTrue(self.db.stop_requested)
        self.assertFalse(self.orch.is_running)
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "stopped")
        self.assertIn("Cancelled", job["error"] or "")

    async def test_shutdown_disconnects_clients(self):
        client = SimpleNamespace(disconnect=AsyncMock())
        self.pool.clients[1] = client
        rt = SimpleNamespace(orch=self.orch, stop=self.pool.close)
        await _shutdown(rt)
        client.disconnect.assert_awaited_once()
        self.assertEqual(self.pool.clients, {})

    async def test_run_async_cleans_up_runtime_even_on_keyboard_interrupt(self):
        parser = build_parser()
        args = parser.parse_args(["list-accounts"])
        fake_db = SimpleNamespace(list_accounts=lambda: [])
        close = AsyncMock()
        fake_orch = SimpleNamespace(active_task=None, stop=lambda: None)
        fake_rt = SimpleNamespace(
            db=fake_db, pool=SimpleNamespace(close=close), orch=fake_orch,
            start=AsyncMock(side_effect=KeyboardInterrupt()), stop=close,
        )
        with patch("app.cli.Runtime", return_value=fake_rt):
            with self.assertRaises(KeyboardInterrupt):
                with redirect_stdout(io.StringIO()):
                    await run_async(args)
        close.assert_awaited_once()

    async def test_parser_exposes_job_control_commands(self):
        parser = build_parser()
        for cmd in ("pause", "resume", "stop"):
            args = parser.parse_args([cmd])
            self.assertEqual(args.cmd, cmd)
            self.assertIn(cmd, parser.format_help())

    async def test_wait_exit_code_reflects_job_status(self):
        parser = build_parser()
        for final_status, expected_code in (("completed", 0), ("failed", 1), ("stopped", 1)):
            close = AsyncMock()
            fake_db = SimpleNamespace(
                get_job=lambda job_id, status=final_status: {"id": job_id, "status": status},
            )
            fake_orch = SimpleNamespace(
                is_running=False,
                start=lambda *a, **k: 7,
                active_task=None,
                stop=lambda: None,
            )
            fake_rt = SimpleNamespace(
                db=fake_db, pool=SimpleNamespace(close=close), orch=fake_orch,
                start=AsyncMock(), stop=close,
            )
            with (
                patch("app.cli.Runtime", return_value=fake_rt),
                patch("app.cli.setup_logging"),
                redirect_stdout(io.StringIO()),
            ):
                code = await run_async(parser.parse_args(["collect", "--wait"]))
            self.assertEqual(code, expected_code, final_status)
            close.assert_awaited_once()

    async def test_run_async_stop_command_closes_clients(self):
        parser = build_parser()
        args = parser.parse_args(["stop"])
        fake_db = SimpleNamespace(set_flag=lambda *_: None)
        close = AsyncMock()
        fake_rt = SimpleNamespace(
            db=fake_db,
            pool=SimpleNamespace(close=close),
            orch=SimpleNamespace(active_task=None, stop=lambda: None),
            stop=close,
        )
        buf = io.StringIO()
        with patch("app.cli.Runtime", return_value=fake_rt):
            with redirect_stdout(buf):
                code = await run_async(args)
        self.assertEqual(code, 0)
        close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
