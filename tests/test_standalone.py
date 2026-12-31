"""Tests for the single-file standalone executable entrypoint and audit."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_standalone  # noqa: E402
import standalone_entry  # noqa: E402


class StandaloneEntryTests(unittest.TestCase):
    def test_choose_language_accepts_number_code_and_default(self):
        self.assertEqual(standalone_entry.choose_language(io.StringIO(""), io.StringIO()), "en")
        self.assertEqual(standalone_entry.choose_language(io.StringIO("2\n"), io.StringIO()), "fa")
        self.assertEqual(standalone_entry.choose_language(io.StringIO("de\n"), io.StringIO()), "de")
        self.assertEqual(standalone_entry.choose_language(io.StringIO("999\n"), io.StringIO()), "en")
        self.assertEqual(standalone_entry.choose_language(io.StringIO("xx\n"), io.StringIO()), "en")

    def test_setup_required_until_configured_and_account_exists(self):
        self.assertTrue(standalone_entry.setup_needed(False, False))
        self.assertTrue(standalone_entry.setup_needed(True, False))
        self.assertFalse(standalone_entry.setup_needed(True, True))

    def test_standalone_sources_have_no_secrets_or_author_identity(self):
        self.assertEqual(build_standalone.audit_standalone(ROOT), [])
        files = {p.relative_to(ROOT).as_posix() for p in build_standalone.standalone_files(ROOT)}
        self.assertIn("app/config.py", files)
        self.assertIn("app/locales/fa.json", files)
        source = (ROOT / "app" / "setup_wizard.py").read_text(encoding="utf-8")
        self.assertNotIn("github.com/manoochehri", source)

    def test_frozen_root_is_next_to_executable(self):
        source = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
        self.assertIn('getattr(sys, "frozen", False)', source)
        self.assertIn("ROOT = Path(sys.executable).resolve().parent", source)


if __name__ == "__main__":
    unittest.main()
