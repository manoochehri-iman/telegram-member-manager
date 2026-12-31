"""Regression tests for the final privacy, security and release-readiness audit."""

from __future__ import annotations

import asyncio
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon.tl.types import PeerUser

from app.account_manager import AccountPool, FloodStop
from app.cli import build_parser, run_async
from app.collector import Collector
from app.config import settings
from app.db import Database
from app.migrator import Migrator
from app.models import JobKind, JobStatus, MemberRecord, utcnow
from app.orchestrator import Orchestrator
from app.permissions import restrict_private_dir, restrict_private_file
from app.rate_limiter import RateLimiter


def _msg(uid: int, mid: int):
    async def get_sender():
        return SimpleNamespace(id=uid, username=f"u{uid}", first_name="U", bot=False)

    return SimpleNamespace(
        id=mid,
        date=utcnow(),
        sender_id=uid,
        from_id=PeerUser(user_id=uid),
        action=None,
        get_sender=get_sender,
    )


class _CollectClient:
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

        async def gen():
            for m in self.messages:
                if max_id is not None and m.id >= max_id:
                    continue
                yield m

        return gen()


class _AddClient:
    def __init__(self):
        self.calls = 0
        self.added: list[int] = []
        self._self_id = 999

    def is_connected(self):
        return True

    async def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, title="Target")

    async def __call__(self, request):
        self.calls += 1
        user_id = getattr(getattr(request, "user_id", None), "user_id", None)
        if user_id is not None:
            self.added.append(user_id)
        return SimpleNamespace()


class ConsentAndAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "consent.db"))
        self.pool = AccountPool(self.db)
        self.acc = self.db.add_account("+989121234567", "consent_session")
        self.db.set_account_status(self.acc.id, "active")
        self.source = self.db.upsert_chat(-100123, title="Source", username="src", kind="source")

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_record_event_requires_active_consent_and_revoke_blocks_new_data(self):
        with self.assertRaises(PermissionError):
            self.db.record_event(
                42, self.source.id, 1, utcnow(), None, MemberRecord(user_id=42, first_name="U")
            )
        self.db.record_consent(42, "signed consent form 2026-01-01")
        self.assertTrue(
            self.db.record_event(
                42, self.source.id, 1, utcnow(), None, MemberRecord(user_id=42, first_name="U")
            )
        )
        self.assertEqual([m.user_id for m in self.db.list_members(require_consent=True)], [42])
        self.assertTrue(self.db.revoke_consent(42))
        self.assertFalse(self.db.has_active_consent(42))
        self.assertEqual(self.db.list_members(require_consent=True), [])
        with self.assertRaises(PermissionError):
            self.db.record_event(
                42, self.source.id, 2, utcnow(), None, MemberRecord(user_id=42, first_name="U")
            )

    async def test_consent_validation_rejects_empty_evidence_and_bad_ids(self):
        with self.assertRaises(ValueError):
            self.db.record_consent(42, "   ")
        for bad in (0, -1, True):
            with self.assertRaises(ValueError):
                self.db.record_consent(bad, "evidence")

    async def test_collect_chat_and_collect_all_require_source_authorization(self):
        client = _CollectClient([_msg(42, 1)])
        self.pool.clients[self.acc.id] = client
        self.db.record_consent(42, "unit-test fixture")
        collector = Collector(self.db, self.pool)
        with self.assertRaises(PermissionError):
            await collector.collect_chat(self.source, self.acc, lookback_days=30)
        results = await collector.collect_all()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["error"], "source_not_authorized")
        self.assertEqual(client.max_ids, [])

    async def test_collector_skips_unconsented_users_and_blocks_when_no_consents(self):
        self.db.authorize_collection(-100123, "written permission from group owner")
        client = _CollectClient([_msg(43, 1)])
        self.pool.clients[self.acc.id] = client
        collector = Collector(self.db, self.pool)
        chat = self.db.get_chat(-100123)
        blocked = await collector.collect_chat(chat, self.acc, lookback_days=30)
        self.assertEqual(blocked["blocked"], "no_consent_records")
        self.assertEqual(blocked["scanned"], 0)
        self.assertEqual(client.max_ids, [])

        self.db.record_consent(42, "unit-test fixture")
        client = _CollectClient([_msg(42, 1), _msg(43, 2)])
        self.pool.clients[self.acc.id] = client
        res = await collector.collect_chat(chat, self.acc, lookback_days=30)
        self.assertEqual(res["new_events"], 1)
        self.assertEqual(res["unique_users"], 1)
        self.assertEqual(res["skipped_no_consent"], 1)
        self.assertEqual([m.user_id for m in self.db.list_members()], [42])

    async def test_collector_stops_on_slow_mode_without_retry_or_rotation(self):
        self.db.authorize_collection(-100123, "written permission")
        self.db.record_consent(42, "unit-test fixture")

        class SlowModeClient(_CollectClient):
            def iter_messages(self, entity, max_id=None, limit=None):
                self.max_ids.append(max_id)

                async def gen():
                    from telethon import errors

                    raise errors.SlowModeWaitError(request=SimpleNamespace(), capture=3)
                    yield  # pragma: no cover

                return gen()

        client = SlowModeClient([])
        self.pool.clients[self.acc.id] = client
        collector = Collector(self.db, self.pool)
        chat = self.db.get_chat(-100123)
        with self.assertRaises(FloodStop) as ctx:
            await collector.collect_chat(chat, self.acc, lookback_days=30)
        self.assertIn("FloodWait", str(ctx.exception))
        self.assertEqual(client.max_ids, [None])
        self.assertEqual(self.db.get_account(self.acc.id).status, "cooldown")

    async def test_orchestrator_preflight_requires_authorization_and_consent(self):
        orch = Orchestrator(self.db, self.pool, RateLimiter())
        with self.assertRaises(RuntimeError) as ctx:
            orch.start(JobKind.COLLECT)
        self.assertIn("authorized", str(ctx.exception))
        self.assertIsNone(self.db.latest_job())
        self.db.authorize_collection(-100123, "written permission")
        with self.assertRaises(RuntimeError) as ctx2:
            orch.start(JobKind.COLLECT)
        self.assertIn("consent", str(ctx2.exception).lower())
        self.assertIsNone(self.db.latest_job())

    async def test_migrator_create_job_and_invite_time_recheck_require_consent(self):
        target = self.db.upsert_chat(-100999, title="Target", username="tgt", kind="target")
        self.db.record_consent(10, "unit-test fixture")
        self.db.record_event(10, self.source.id, 1, utcnow(), self.acc.id, MemberRecord(user_id=10, first_name="U"))
        self.db.record_consent(11, "unit-test fixture")
        self.db.record_event(11, self.source.id, 2, utcnow(), self.acc.id, MemberRecord(user_id=11, first_name="V"))
        self.db.revoke_consent(11)

        client = _AddClient()
        self.pool.clients[self.acc.id] = client
        mig = Migrator(self.db, self.pool, RateLimiter())
        job_id = mig.create_job(resume_existing=False)
        self.assertEqual(self.db.job_counts(job_id)["total"], 1)
        with self.db.connect() as conn:
            item_users = [r[0] for r in conn.execute("SELECT user_id FROM job_items WHERE job_id=?", (job_id,))]
        self.assertEqual(item_users, [10])

        # Consent is revoked after queueing but before the invite is sent.
        self.db.revoke_consent(10)
        with (
            patch.object(settings, "enable_real_actions", True),
            patch.object(AccountPool, "check_admin", new=AsyncMock(return_value=True)),
        ):
            summary = await mig.run_job(job_id)
        self.assertEqual(client.calls, 0)
        self.assertEqual(summary["skipped"], 1)
        with self.db.connect() as conn:
            item = conn.execute("SELECT status, last_error FROM job_items WHERE job_id=?", (job_id,)).fetchone()
        self.assertEqual(item["status"], "skipped")
        self.assertEqual(item["last_error"], "no_consent")

        with self.assertRaises(RuntimeError):
            mig.create_job(resume_existing=False)
        self.assertEqual(target.kind, "target")


class ErasureAndBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "erase.db"))
        self.source = self.db.upsert_chat(-100123, title="Source", kind="source")
        self.target = self.db.upsert_chat(-100999, title="Target", kind="target")

    def tearDown(self):
        self.tmp.cleanup()

    def _old(self) -> str:
        return (utcnow() - timedelta(days=120)).isoformat()

    def test_purge_member_removes_consents_logs_job_items_and_managed_backups(self):
        self.db.record_consent(42, "unit-test fixture")
        self.db.record_event(42, self.source.id, 1, utcnow(), None, MemberRecord(user_id=42, first_name="U"))
        self.db.log_event("INFO", "test", "member 42 event", {"user_id": 42})
        self.db.log_event("INFO", "test", "unrelated event", {"user_id": 99})
        backup = self.db.backup("backup.db")
        self.assertTrue(backup.exists())
        job_id = self.db.create_job(JobKind.MIGRATE, {"target_entity_id": -100999})
        self.db.add_job_item(job_id, user_id=42, entity_id=-100999)

        preview = self.db.purge_member(42, dry_run=True)
        self.assertEqual(preview["members"], 1)
        self.assertEqual(preview["consents"], 1)
        self.assertEqual(preview["activity_log"], 1)
        self.assertEqual(preview["backups"], 1)
        self.assertTrue(backup.exists())
        self.assertTrue(self.db.has_active_consent(42))

        removed = self.db.purge_member(42)
        self.assertEqual(removed["members"], 1)
        self.assertEqual(removed["consents"], 1)
        self.assertEqual(removed["activity_log"], 1)
        self.assertEqual(removed["job_items"], 1)
        self.assertEqual(removed["backups"], 1)
        self.assertFalse(backup.exists())
        self.assertFalse(self.db.has_active_consent(42))
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM activity_log WHERE extra LIKE '%\"user_id\": 42%'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM activity_log").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM job_items WHERE user_id=42").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM backups").fetchone()[0], 0)

    def test_purge_expired_removes_old_logs_pending_jobs_and_backups(self):
        old = self._old()
        self.db.record_consent(101, "unit-test fixture", granted_at=utcnow() - timedelta(days=120))
        self.db.record_event(101, self.source.id, 1, utcnow() - timedelta(days=120), None, MemberRecord(user_id=101, first_name="Old"))
        with self.db.connect() as conn:
            conn.execute("UPDATE members SET collected_at=? WHERE user_id=101", (old,))
            conn.execute(
                "INSERT INTO activity_log(ts, level, scope, message, extra) VALUES (?, 'INFO', 'test', 'old', NULL)",
                (old,),
            )
            conn.execute(
                "INSERT INTO pending_chats(link, kind, created_at) VALUES (?, 'source', ?)",
                ("https://t.me/+AbCdEfGhIjKlMnOp", old),
            )
        job_id = self.db.create_job(JobKind.MIGRATE, {"target_entity_id": -100999})
        self.db.add_job_item(job_id, user_id=101, entity_id=-100999)
        self.db.update_job(job_id, JobStatus.PARTIAL, "old")
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE jobs SET created_at=?, started_at=?, finished_at=? WHERE id=?",
                (old, old, old, job_id),
            )
        backup = self.db.backup("old_backup.db")
        with self.db.connect() as conn:
            conn.execute("UPDATE backups SET created_at=? WHERE path=?", (old, str(backup.resolve())))

        removed = self.db.purge_expired_members(90)
        self.assertEqual(removed, {
            "members": 1, "events": 1, "job_items": 1, "consents": 1,
            "activity_log": 1, "pending_chats": 1, "jobs": 1, "backups": 1,
        })
        self.assertFalse(backup.exists())
        with self.db.connect() as conn:
            for table in ("members", "member_events", "job_items", "consents", "activity_log", "pending_chats", "jobs", "backups"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)

    def test_backup_is_confined_to_database_directory_and_tracked(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        outside = Path(other.name) / "escape.db"
        with self.assertRaises(ValueError):
            self.db.backup(outside)
        self.assertFalse(outside.exists())
        with self.assertRaises(ValueError):
            self.db.backup(self.db.path)
        inside = self.db.backup("nested/tracked.db")
        self.assertTrue(inside.is_relative_to(self.db.path.parent.resolve()))
        self.assertTrue(inside.exists())
        with self.db.connect() as conn:
            rows = [r["path"] for r in conn.execute("SELECT path FROM backups")]
        self.assertEqual(rows, [str(inside.resolve())])
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(inside.stat().st_mode), 0o600)


class PermissionFailClosedTests(unittest.TestCase):
    def test_restrict_private_dir_protects_tree_and_new_children(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private"
            (root / "sub").mkdir(parents=True)
            (root / "sub" / "old.txt").write_text("old", encoding="utf-8")
            restrict_private_dir(root)
            new_file = root / "sub" / "new.txt"
            new_file.write_text("new", encoding="utf-8")
            new_dir = root / "newdir"
            new_dir.mkdir()
            deep = new_dir / "deep.txt"
            deep.write_text("deep", encoding="utf-8")
            if sys.platform == "win32":
                from app.permissions import _current_sid

                sid = _current_sid()
                script = (
                    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                    "$acl = Get-Acl -LiteralPath $env:MM_TEST_TARGET; "
                    "foreach ($r in $acl.Access) { "
                    "$r.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value }"
                )
                for path in (root, root / "sub" / "old.txt", new_file, new_dir, deep):
                    env = dict(os.environ)
                    env["MM_TEST_TARGET"] = str(path)
                    res = subprocess.run(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                        capture_output=True, text=True, env=env, check=False,
                    )
                    sids = [line.strip() for line in res.stdout.splitlines() if line.strip()]
                    self.assertEqual(sids, [sid], f"{path.name} ACL is not owner-only")
            else:
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(new_file.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(new_dir.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(deep.stat().st_mode), 0o600)

    def test_permission_failures_raise_instead_of_silently_ignoring(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "secret.txt"
            target.write_text("secret", encoding="utf-8")
            if sys.platform == "win32":
                with patch("app.permissions._current_sid", return_value=None):
                    with self.assertRaises(PermissionError):
                        restrict_private_file(target)
                with patch(
                    "app.permissions._run",
                    return_value=SimpleNamespace(returncode=1, stdout="", stderr="denied"),
                ):
                    with self.assertRaises(PermissionError):
                        restrict_private_file(target)
            else:
                with patch("app.permissions.os.chmod", side_effect=OSError("denied")):
                    with self.assertRaises(PermissionError):
                        restrict_private_file(target)


class CliAndSessionSecurityTests(unittest.IsolatedAsyncioTestCase):
    def _fake_rt(self, db=None, pool=None, orch=None):
        close = AsyncMock()
        if orch is None:
            orch = SimpleNamespace(active_task=None, stop=lambda: None)
        if pool is None:
            pool = SimpleNamespace(close=close)
        return SimpleNamespace(
            db=db, pool=pool, orch=orch, start=AsyncMock(), stop=close, close=close,
        )

    async def test_cli_mode_on_requires_explicit_confirmation(self):
        parser = build_parser()
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_text("ENABLE_REAL_ACTIONS=false\n", encoding="utf-8")
            close = AsyncMock()
            fake_rt = SimpleNamespace(
                db=None, pool=SimpleNamespace(close=close),
                orch=SimpleNamespace(active_task=None, stop=lambda: None), stop=close,
            )
            with (
                patch("app.safety._ENV_FILE", env),
                patch.object(settings, "enable_real_actions", False),
                patch.dict(os.environ, {"ENABLE_REAL_ACTIONS": "false"}),
                patch("app.cli.Runtime", return_value=fake_rt),
                patch("app.cli.setup_logging"),
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = await run_async(parser.parse_args(["mode", "on"]))
                self.assertEqual(code, 1)
                self.assertIn("Refusing to enable LIVE mode", out.getvalue())
                self.assertIn("ENABLE_REAL_ACTIONS=false", env.read_text(encoding="utf-8"))
                self.assertFalse(settings.enable_real_actions)

                with redirect_stdout(io.StringIO()):
                    code = await run_async(parser.parse_args(["mode", "on", "--confirm"]))
                self.assertEqual(code, 0)
                self.assertIn("ENABLE_REAL_ACTIONS=true", env.read_text(encoding="utf-8"))
                self.assertTrue(settings.enable_real_actions)
                with redirect_stdout(io.StringIO()):
                    await run_async(parser.parse_args(["mode", "off"]))
                self.assertFalse(settings.enable_real_actions)
                settings.enable_real_actions = False

    async def test_cli_masks_phone_numbers_in_login_and_accounts(self):
        parser = build_parser()
        fake_db = SimpleNamespace(
            list_accounts=lambda: [
                SimpleNamespace(
                    id=1, phone="+989121234567", status="active",
                    adds_last_hour=0, adds_today=0, flood_until=None,
                )
            ]
        )
        fake_pool = SimpleNamespace(
            client=lambda _id: None,
            login=AsyncMock(return_value=SimpleNamespace(id=1, phone="+989121234567")),
            close=AsyncMock(),
        )
        fake_rt = self._fake_rt(db=fake_db, pool=fake_pool)
        with (
            patch("app.cli.Runtime", return_value=fake_rt),
            patch("app.cli.setup_logging"),
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(await run_async(parser.parse_args(["list-accounts"])), 0)
            self.assertNotIn("989121234567", out.getvalue())
            self.assertIn("<phone>", out.getvalue())
            self.assertIn("#1", out.getvalue())

            out2 = io.StringIO()
            with redirect_stdout(out2):
                self.assertEqual(
                    await run_async(parser.parse_args(["login", "+989121234567"])), 0
                )
            self.assertNotIn("989121234567", out2.getvalue())
            self.assertIn("account=#1", out2.getvalue())

    async def test_export_session_writes_private_file_and_does_not_store_session_in_db(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(str(Path(td) / "export.db"))
            acc = db.add_account("+989121234567", "sess")
            pool = AccountPool(db)

            from telethon.crypto import AuthKey

            class _Session:
                auth_key = AuthKey(b"\x01" * 256)
                dc_id = 2
                server_address = "149.154.167.50"
                port = 443

            class _Client:
                session = _Session()

                def is_connected(self):
                    return True

            pool.clients[acc.id] = _Client()
            val = await pool.export_session_string(acc.id)
            self.assertTrue(val)
            self.assertIsNone(db.get_account(acc.id).session_string)

            parser = build_parser()
            out_file = Path(td) / "exported.session"
            fake_rt = self._fake_rt(db=db, pool=pool)
            with (
                patch("app.cli.Runtime", return_value=fake_rt),
                patch("app.cli.setup_logging"),
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = await run_async(
                        parser.parse_args([
                            "export-session", "+989121234567", "--out", str(out_file),
                        ])
                    )
            self.assertEqual(code, 0)
            self.assertEqual(out_file.read_text(encoding="utf-8"), val)
            self.assertNotIn(val, out.getvalue())
            self.assertIsNone(db.get_account(acc.id).session_string)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(out_file.stat().st_mode), 0o600)

    async def test_cli_consent_and_source_authorization_commands(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(str(Path(td) / "cmds.db"))
            pool = AccountPool(db)
            orch = Orchestrator(db, pool, RateLimiter())
            db.upsert_chat(-100123, title="Source", username="srcchat", kind="source")
            fake_rt = self._fake_rt(db=db, pool=pool, orch=orch)
            parser = build_parser()

            async def run(argv):
                buf = io.StringIO()
                with (
                    patch("app.cli.Runtime", return_value=fake_rt),
                    patch("app.cli.setup_logging"),
                    redirect_stdout(buf),
                ):
                    code = await run_async(parser.parse_args(argv))
                return code, buf.getvalue()

            code, out = await run(["authorize-source", "@srcchat", "--basis", "written group-owner permission"])
            self.assertEqual(code, 0, out)
            self.assertTrue(db.get_chat(-100123).collection_authorized)
            self.assertIn("written group-owner permission", db.get_chat(-100123).authorization_basis)

            code, out = await run(["record-consent", "42", "--evidence", "signed opt-in 2026-01-01"])
            self.assertEqual(code, 0, out)
            self.assertTrue(db.has_active_consent(42))
            code, out = await run(["list-consents"])
            self.assertEqual(code, 0, out)
            self.assertIn("user_id=42", out)

            code, out = await run(["revoke-source", "@srcchat"])
            self.assertEqual(code, 0, out)
            self.assertFalse(db.get_chat(-100123).collection_authorized)
            code, out = await run(["revoke-consent", "42"])
            self.assertEqual(code, 0, out)
            self.assertFalse(db.has_active_consent(42))
            code, out = await run(["list-consents"])
            self.assertEqual(code, 0, out)
            self.assertIn("No active consent records", out)

            code, out = await run(["authorize-source", "@missing", "--basis", "x"])
            self.assertEqual(code, 1)
            self.assertIn("ERROR", out)


class RuntimeRetentionAndAdminTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_applies_retention_even_without_bot(self):
        from app.runtime import Runtime

        with tempfile.TemporaryDirectory() as td:
            db = Database(str(Path(td) / "rt.db"))
            source = db.upsert_chat(-100123, title="Source", kind="source")
            old = utcnow() - timedelta(days=120)
            db.record_consent(101, "fixture", granted_at=old)
            db.record_event(101, source.id, 1, old, None, MemberRecord(user_id=101, first_name="Old"))
            with db.connect() as conn:
                conn.execute("UPDATE members SET collected_at=? WHERE user_id=101", (old.isoformat(),))
            rt = Runtime.__new__(Runtime)
            rt.db = db
            rt.pool = SimpleNamespace(load_all=AsyncMock(return_value=0))
            with (
                patch.object(settings, "member_retention_days", 90),
                patch.object(type(settings), "validate_runtime", return_value=None),
            ):
                await rt.start(require_bot=False)
            self.assertEqual(db.member_stats()["total"], 0)
            self.assertFalse(db.has_active_consent(101))

    async def test_admin_middleware_denies_callback_from_non_admin(self):
        from app.bot import AdminMiddleware

        with tempfile.TemporaryDirectory() as td:
            db = Database(str(Path(td) / "cb.db"))
            mw = AdminMiddleware(db)
            answers = []
            called = []

            class FakeCallbackQuery:
                async def answer(self, text, **kwargs):
                    answers.append((text, kwargs))

            async def handler(event, data):
                called.append(True)

            with patch.object(settings, "admin_ids", [12345]), patch("app.bot.types.CallbackQuery", FakeCallbackQuery):
                result = await mw(handler, FakeCallbackQuery(), {"event_from_user": SimpleNamespace(id=999)})
            self.assertIsNone(result)
            self.assertEqual(called, [])
            self.assertEqual(len(answers), 1)
            self.assertTrue(answers[0][1].get("show_alert"))


if __name__ == "__main__":
    unittest.main()
