"""Checks for the Authenticode signing workflow."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import sign_exe  # noqa: E402


class SigningTests(unittest.TestCase):
    def test_signtool_is_pinned_and_verified(self):
        self.assertEqual(sign_exe.NUGET_VERSION, "10.0.26100.7175")
        self.assertEqual(len(sign_exe.NUPKG_SHA256), 64)
        self.assertIn("microsoft.windows.sdk.buildtools", sign_exe.NUPKG_URL)

    def test_password_only_from_environment(self):
        source = (ROOT / "tools" / "sign_exe.py").read_text(encoding="utf-8")
        self.assertNotIn("--password", source)
        self.assertIn("MM_SIGNING_PASSWORD", source)
        self.assertIn("/fd", source)
        self.assertIn("/tr", source)

    def test_certificates_are_git_ignored(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pattern in (".tools/", "*.pfx", "*.cer"):
            self.assertIn(pattern, gitignore)

    def test_readme_explains_trusted_certificate_requirement(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("MM_SIGNING_PASSWORD", readme)
        self.assertIn("self-signed", readme.lower())
        self.assertIn("code-signing certificate", readme.lower())


if __name__ == "__main__":
    unittest.main()
