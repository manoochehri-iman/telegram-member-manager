"""Tests for the runtime LIVE / DRY-RUN toggle."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import settings
from app.safety import is_live, set_live_mode


class SafetyTests(unittest.TestCase):
    def test_toggle_updates_memory_and_env_file_only(self):
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_text(
                "# local config\n"
                "API_ID=2040\n"
                "ENABLE_REAL_ACTIONS=false\n"
                "OWNED_TARGET_ONLY=true\n",
                encoding="utf-8",
            )
            with patch.object(settings, "enable_real_actions", False):
                set_live_mode(True, env_path=env)
                self.assertTrue(is_live())
                text = env.read_text(encoding="utf-8")
                self.assertIn("ENABLE_REAL_ACTIONS=true", text)
                self.assertIn("API_ID=2040", text)
                self.assertIn("OWNED_TARGET_ONLY=true", text)
                self.assertIn("# local config", text)

                set_live_mode(False, env_path=env)
                self.assertFalse(is_live())
                self.assertIn("ENABLE_REAL_ACTIONS=false", env.read_text(encoding="utf-8"))
                self.assertEqual(text.count("ENABLE_REAL_ACTIONS="), 1)

    def test_toggle_appends_missing_key(self):
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_text("API_ID=2040\n", encoding="utf-8")
            with patch.object(settings, "enable_real_actions", False):
                set_live_mode(True, env_path=env)
                self.assertIn("ENABLE_REAL_ACTIONS=true", env.read_text(encoding="utf-8"))
                self.assertTrue(is_live())

    def test_cli_mode_has_on_off_status(self):
        from app.cli import build_parser

        args = build_parser().parse_args(["mode", "on"])
        self.assertEqual(args.cmd, "mode")
        self.assertEqual(args.state, "on")


if __name__ == "__main__":
    unittest.main()
