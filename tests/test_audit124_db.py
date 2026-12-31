"""Regression tests for audit124 SQLite integrity, schema version and backup."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.cli import build_parser, run_async
from app.config import ROOT, Settings, settings
from app.db import Database, SCHEMA_VERSION
from app.models import MemberRecord


class DbIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_schema_version_recorded_and_newer_db_rejected(self) -> None:
        db = Database(str(self.path))
        with db.connect() as conn:
            self.assertEqual(int(conn.execute("PRAGMA user_version").fetchone()[0]), SCHEMA_VERSION)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with self.assertRaisesRegex(RuntimeError, "newer than supported"):
            Database(str(self.path))

    def test_corrupt_db_fails_cleanly_without_rewriting_or_locking(self) -> None:
        garbage = b"not a sqlite database" * 10
        self.path.write_bytes(garbage)
        with self.assertRaises(RuntimeError):
            Database(str(self.path))
        self.assertEqual(self.path.read_bytes(), garbage)
        # Connection must have been closed even though PRAGMA failed.
        self.path.unlink()

    def test_record_event_rolls_back_event_if_member_write_fails(self) -> None:
        db = Database(str(self.path))
        chat = db.upsert_chat(-100123, title="Source")
        db.record_consent(42, "unit-test fixture")
        with db.connect() as conn:
            conn.execute(
                "CREATE TRIGGER fail_member BEFORE INSERT ON members "
                "BEGIN SELECT RAISE(ABORT, 'forced'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            db.record_event(
                42, chat.id, 1, datetime.now(timezone.utc), None,
                MemberRecord(user_id=42, first_name="U"),
            )
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM member_events").fetchone()[0], 0)

    def test_backup_captures_wal_data_and_passes_integrity_check(self) -> None:
        db = Database(str(self.path))
        chat = db.upsert_chat(-100123, title="Source")
        db.record_consent(42, "unit-test fixture")
        db.record_event(
            42, chat.id, 7, datetime.now(timezone.utc), None,
            MemberRecord(user_id=42, first_name="U"),
        )
        dest = Path(self.tmp.name) / "backup.db"
        self.assertEqual(db.backup(dest), dest)
        conn = sqlite3.connect(dest)
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM member_events").fetchone()[0], 1)
        finally:
            conn.close()
        with self.assertRaises(ValueError):
            db.backup(self.path)

    def test_settings_paths_cannot_escape_application_root(self) -> None:
        with self.assertRaises(ValueError):
            Settings._resolve("../outside.db")
        self.assertTrue(Settings._resolve("data/state.db").is_relative_to(ROOT.resolve()))

    def test_cli_backup_and_reset_db_path_guard(self) -> None:
        db_path = Path(self.tmp.name) / "cli.db"
        db = Database(str(db_path))
        chat = db.upsert_chat(-100123, title="Source")
        db.record_consent(42, "unit-test fixture")
        db.record_event(
            42, chat.id, 1, datetime.now(timezone.utc), None,
            MemberRecord(user_id=42, first_name="U"),
        )
        dest = Path(self.tmp.name) / "cli_backup.db"
        parser = build_parser()
        with patch.object(Settings, "db_file", property(lambda _self: db_path)):
            self.assertEqual(
                asyncio.run(run_async(parser.parse_args(["backup", str(dest)]))), 0
            )
            self.assertTrue(dest.exists())
            with patch("app.cli.Runtime") as fake_rt:
                fake_rt.return_value.db.path = Path(self.tmp.name) / "other.db"
                self.assertEqual(
                    asyncio.run(run_async(parser.parse_args(["reset-db", "--yes"]))), 1
                )
            self.assertTrue(db_path.exists())


if __name__ == "__main__":
    unittest.main()
