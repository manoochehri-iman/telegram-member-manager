"""Regression tests for member data retention (items 87/88)."""

from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from app.cli import build_parser, run_async
from app.config import Settings, settings
from app.db import Database
from app.models import JobKind, MemberRecord, utcnow
from app.orchestrator import Orchestrator
from app.runtime import Runtime


def _seed(db: Database) -> None:
    source = db.upsert_chat(-100123, title="Source", kind="source")
    target = db.upsert_chat(-100999, title="Target", kind="target")
    old = utcnow() - timedelta(days=120)
    recent = utcnow() - timedelta(days=5)
    old_member = MemberRecord(user_id=101, first_name="Old", username="old")
    new_member = MemberRecord(user_id=202, first_name="New", username="new")
    db.record_consent(101, "unit-test fixture", granted_at=old)
    db.record_consent(202, "unit-test fixture", granted_at=recent)
    db.record_event(101, source.id, 1, old, None, old_member)
    db.record_event(101, source.id, 2, old, None, old_member)
    db.record_event(202, source.id, 1, recent, None, new_member)
    # Simulate an old collected record (collected_at defaults to "now").
    with db.connect() as conn:
        conn.execute(
            "UPDATE members SET collected_at=? WHERE user_id=101", (old.isoformat(),)
        )
    job_id = db.create_job(JobKind.MIGRATE, {"target_entity_id": target.entity_id})
    db.add_job_item(job_id, user_id=101, entity_id=target.entity_id)
    db.add_job_item(job_id, user_id=202, entity_id=target.entity_id)


class RetentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "retention.db"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_purge_expired_members_removes_profiles_events_and_job_items(self) -> None:
        _seed(self.db)
        preview = self.db.purge_expired_members(90, dry_run=True)
        self.assertEqual(preview, {
            "members": 1, "events": 2, "job_items": 1, "consents": 1,
            "activity_log": 0, "pending_chats": 0, "jobs": 0, "backups": 0,
        })
        self.assertEqual(self.db.member_stats()["total"], 2)

        removed = self.db.purge_expired_members(90)
        self.assertEqual(removed, {
            "members": 1, "events": 2, "job_items": 1, "consents": 1,
            "activity_log": 0, "pending_chats": 0, "jobs": 0, "backups": 0,
        })
        with self.db.connect() as conn:
            member_ids = [r[0] for r in conn.execute("SELECT user_id FROM members ORDER BY user_id")]
            event_users = [r[0] for r in conn.execute("SELECT DISTINCT user_id FROM member_events")]
            item_users = [r[0] for r in conn.execute("SELECT user_id FROM job_items ORDER BY user_id")]
        self.assertEqual(member_ids, [202])
        self.assertEqual(event_users, [202])
        self.assertEqual(item_users, [202])

        with self.assertRaises(ValueError):
            self.db.purge_expired_members(0)

    def test_purge_member_removes_all_related_records(self) -> None:
        _seed(self.db)
        preview = self.db.purge_member(202, dry_run=True)
        self.assertEqual(preview, {
            "members": 1, "events": 1, "job_items": 1, "consents": 1,
            "activity_log": 0, "pending_chats": 0, "jobs": 0, "backups": 0,
        })
        self.assertEqual(self.db.member_stats()["total"], 2)

        removed = self.db.purge_member(202)
        self.assertEqual(removed, {
            "members": 1, "events": 1, "job_items": 1, "consents": 1,
            "activity_log": 0, "pending_chats": 0, "jobs": 0, "backups": 0,
        })
        with self.db.connect() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM member_events WHERE user_id=202").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM job_items WHERE user_id=202").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM members WHERE user_id=202").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM member_events WHERE user_id=101").fetchone()[0], 2
            )
        self.assertEqual(self.db.purge_member(999), {
            "members": 0, "events": 0, "job_items": 0, "consents": 0,
            "activity_log": 0, "pending_chats": 0, "jobs": 0, "backups": 0,
        })

    def test_freshly_collected_old_activity_is_not_purged_immediately(self) -> None:
        source = self.db.upsert_chat(-100123, title="Source", kind="source")
        old = utcnow() - timedelta(days=200)
        self.db.record_consent(303, "unit-test fixture", granted_at=old)
        self.db.record_event(
            303, source.id, 1, old, None,
            MemberRecord(user_id=303, first_name="Historic"),
        )
        # collected_at is "now", so retention must keep the freshly stored record
        # even though the source message itself is older than 90 days.
        self.assertEqual(
            self.db.purge_expired_members(90),
            {"members": 0, "events": 0, "job_items": 0, "consents": 0,
             "activity_log": 0, "pending_chats": 0, "jobs": 0, "backups": 0},
        )
        self.assertEqual(self.db.member_stats()["total"], 1)

    def test_retention_setting_must_be_non_negative(self) -> None:
        self.assertEqual(Settings(_env_file=None, member_retention_days=0).member_retention_days, 0)
        self.assertEqual(Settings(_env_file=None, member_retention_days=30).member_retention_days, 30)
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, member_retention_days=-1)

    def test_runtime_and_orchestrator_apply_retention(self) -> None:
        _seed(self.db)
        rt = Runtime.__new__(Runtime)
        rt.db = self.db
        with patch.object(settings, "member_retention_days", 90):
            self.assertEqual(rt.purge_expired_members()["members"], 1)

        _seed(self.db)  # repopulates 101 (old) alongside existing 202
        orch = Orchestrator.__new__(Orchestrator)
        orch.db = self.db
        with patch.object(settings, "member_retention_days", 0):
            orch._purge_expired_members()
            self.assertEqual(self.db.member_stats()["total"], 2)
        with patch.object(settings, "member_retention_days", 90):
            orch._purge_expired_members()
            self.assertEqual(self.db.member_stats()["total"], 1)
            self.assertEqual(rt.purge_expired_members()["members"], 0)

    def test_cli_purge_commands_require_confirmation(self) -> None:
        _seed(self.db)
        parser = build_parser()
        close = AsyncMock()
        fake_rt = SimpleNamespace(
            db=self.db,
            pool=SimpleNamespace(close=close),
            orch=SimpleNamespace(active_task=None, stop=lambda: None),
            stop=close,
        )

        def run(argv: list[str]) -> tuple[int, str]:
            buf = io.StringIO()
            with (
                patch("app.cli.Runtime", return_value=fake_rt),
                patch("app.cli.setup_logging"),
                redirect_stdout(buf),
            ):
                code = asyncio.run(run_async(parser.parse_args(argv)))
            return code, buf.getvalue()

        code, out = run(["purge-members", "--older-than", "90"])
        self.assertEqual(code, 0)
        self.assertIn("Would permanently delete members older than 90 days", out)
        self.assertEqual(self.db.member_stats()["total"], 2)

        code, out = run(["purge-members", "--older-than", "0"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR", out)

        code, out = run(["purge-member", "202"])
        self.assertEqual(code, 0)
        self.assertIn("Would permanently delete user_id=202", out)
        self.assertEqual(self.db.member_stats()["total"], 2)

        code, out = run(["purge-member", "202", "--yes"])
        self.assertEqual(code, 0)
        self.assertIn("Purged user_id=202", out)
        self.assertEqual(self.db.member_stats()["total"], 1)

        code, out = run(["purge-members", "--older-than", "90", "--yes"])
        self.assertEqual(code, 0)
        self.assertIn("Purged members older than 90 days", out)
        self.assertEqual(self.db.member_stats()["total"], 0)
        self.assertEqual(close.await_count, 5)


if __name__ == "__main__":
    unittest.main()
