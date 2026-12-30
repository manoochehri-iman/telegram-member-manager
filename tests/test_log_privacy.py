"""Privacy regression tests for log redaction and stored/displayed errors."""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.joiner import parse_chat_link
from app.logging_setup import RedactingFilter, redact, setup_logging
from app.models import JobKind
from app.orchestrator import Orchestrator


class LogPrivacyTests(unittest.TestCase):
    def test_redact_covers_all_invite_forms_and_secrets(self):
        sample = (
            "phone=+989123456789 token=123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm "
            "hash=" + "a" * 32 + " "
            "https://t.me/+AbCdEfGhIjKlMnOp https://t.me/joinchat/AbCdEfGhIjKlMnOp "
            "https://t.me/c/1001234567/AbCdEfGhIjKlMnOp invite_hash=AbCdEfGhIjKlMnOp"
        )
        out = redact(sample)
        for secret in ("+989123456789", "a" * 32, "AbCdEfGhIjKlMnOp"):
            self.assertNotIn(secret, out)
        self.assertEqual(out.count("<invite>"), 4)

    def test_chatref_label_withholds_invite_hash(self):
        for link in (
            "https://t.me/+AbCdEfGhIjKlMnOp",
            "https://t.me/joinchat/AbCdEfGhIjKlMnOp",
            "https://t.me/c/1001234567/AbCdEfGhIjKlMnOp",
        ):
            self.assertNotIn("AbCdEfGhIjKlMnOp", parse_chat_link(link).label)

    def test_setup_logging_redacts_records_from_child_loggers(self):
        root = logging.getLogger("app")
        old_handlers, old_filters, old_level = list(root.handlers), list(root.filters), root.level
        with tempfile.TemporaryDirectory() as td:
            try:
                from types import SimpleNamespace

                with patch("app.logging_setup.settings", SimpleNamespace(log_path=Path(td), log_level="INFO")):
                    setup_logging()
                    logging.getLogger("app.accounts").info(
                        "connected as +989123456789 via https://t.me/joinchat/AbCdEfGhIjKlMnOp"
                    )
                text = (Path(td) / "app.log").read_text(encoding="utf-8")
                self.assertIn("<phone>", text)
                self.assertIn("<invite>", text)
                self.assertNotIn("989123456789", text)
                self.assertNotIn("AbCdEfGhIjKlMnOp", text)
            finally:
                root.handlers.clear()
                root.handlers.extend(old_handlers)
                root.filters.clear()
                root.filters.extend(old_filters)
                root.setLevel(old_level)

    def test_redacting_filter_preserves_redacted_traceback(self):
        flt = RedactingFilter()
        rec = logging.LogRecord("app.test", logging.INFO, __file__, 1, "boom", (), None)
        try:
            raise RuntimeError("phone +989123456789")
        except RuntimeError:
            import sys
            rec.exc_info = sys.exc_info()
        flt.filter(rec)
        self.assertIsNone(rec.exc_info)
        self.assertIn("<phone>", rec.exc_text)
        self.assertNotIn("989123456789", rec.exc_text)


class OrchestratorErrorPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_pipeline_error_is_stored_redacted(self):
        from app.db import Database

        with tempfile.TemporaryDirectory() as td:
            db = Database(str(Path(td) / "priv.db"))
            orch = Orchestrator(db, None, None)  # type: ignore[arg-type]
            job_id = db.create_job(JobKind.COLLECT)
            with patch.object(
                orch.collector, "collect_all",
                side_effect=RuntimeError("failed with +989123456789 and https://t.me/+AbCdEfGhIjKlMnOp"),
            ):
                await orch._execute(job_id, JobKind.COLLECT)
            job = db.get_job(job_id)
            self.assertEqual(job["status"], "failed")
            self.assertNotIn("989123456789", job["error"])
            self.assertNotIn("AbCdEfGhIjKlMnOp", job["error"])


if __name__ == "__main__":
    unittest.main()
