"""Privacy and payload checks for the standalone .exe launcher."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from build_exe import audit_payload  # noqa: E402
from exe_launcher import extract_payload, iter_payload  # noqa: E402


class ExePayloadTests(unittest.TestCase):
    def test_payload_includes_installer_and_all_locales(self):
        rels = {p.as_posix() for p in iter_payload(ROOT)}
        self.assertIn("install.bat", rels)
        self.assertIn("run.bat", rels)
        self.assertIn("requirements.txt", rels)
        self.assertIn(".env.example", rels)
        locales = [p for p in rels if p.startswith("app/locales/") and p.endswith(".json")]
        self.assertEqual(len(locales), 29)

    def test_payload_never_contains_local_secrets_or_state(self):
        rels = [p.as_posix() for p in iter_payload(ROOT)]
        self.assertNotIn(".env", rels)
        for rel in rels:
            parts = rel.split("/")
            self.assertFalse(
                any(p in {".git", ".venv", ".tools", "dist", "build", "sessions", "data", "logs", "__pycache__"} for p in parts),
                rel,
            )
            self.assertFalse(rel.endswith((".session", ".pyc", ".db")), rel)

    def test_audit_flags_real_secret_but_allows_documented_placeholders(self):
        self.assertEqual(audit_payload(ROOT), [])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app").mkdir()
            (root / "app" / "demo.txt").write_text("dummy=0123456789abcdef0123456789abcdef\n", encoding="utf-8")
            self.assertEqual(audit_payload(root), [])
            (root / "app" / "leak.txt").write_text("phone=+989123456789\n", encoding="utf-8")
            self.assertIn(Path("app/leak.txt"), audit_payload(root))

    def test_extract_payload_copies_public_files_without_env(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            dst = Path(td) / "dst"
            (src / "app").mkdir(parents=True)
            (src / "app" / "i18n.py").write_text("print('ok')\n", encoding="utf-8")
            (src / ".env").write_text("BOT_TOKEN=secret\n", encoding="utf-8")
            (src / ".env.example").write_text("BOT_TOKEN=placeholder\n", encoding="utf-8")
            self.assertEqual(extract_payload(src, dst), 2)
            self.assertTrue((dst / "app" / "i18n.py").is_file())
            self.assertTrue((dst / ".env.example").is_file())
            self.assertFalse((dst / ".env").exists())
            self.assertEqual(extract_payload(src, dst), 0)


if __name__ == "__main__":
    unittest.main()
