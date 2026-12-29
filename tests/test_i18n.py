"""Tests for locale catalog completeness and UI consistency."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app.bot import BOT_COMMANDS
from app.i18n import LANGUAGES, LANG_CODES, load_catalog, normalize_lang, resolve_choice, t

PH = re.compile(r"\{(\w+)\}")


class LocaleTests(unittest.TestCase):
    def test_29_languages_no_russian_or_nepali(self):
        self.assertEqual(len(LANGUAGES), 29)
        self.assertEqual(len(LANG_CODES), 29)
        self.assertNotIn("ru", LANG_CODES)
        self.assertNotIn("ne", LANG_CODES)
        for code in ("de", "fr", "nl"):
            label = dict(LANGUAGES)[code]
            self.assertTrue(any(x in label for x in ("Belgium", "Switzerland")))

    def test_every_catalog_matches_english_keys_and_placeholders(self):
        en = load_catalog("en")
        for code, _ in LANGUAGES:
            cat = load_catalog(code)
            self.assertEqual(set(cat), set(en), f"Key mismatch in {code}")
            for key, template in en.items():
                self.assertEqual(
                    set(PH.findall(cat[key])),
                    set(PH.findall(template)),
                    f"Placeholder mismatch in {code}.{key}",
                )
                self.assertTrue(cat[key].strip(), f"Empty string in {code}.{key}")

    def test_locale_files_exist_and_are_only_known_codes(self):
        files = {p.stem for p in (Path(__file__).resolve().parents[1] / "app" / "locales").glob("*.json")}
        self.assertEqual(files, set(LANG_CODES))

    def test_normalize_and_resolve(self):
        self.assertEqual(normalize_lang("FA"), "fa")
        self.assertEqual(normalize_lang("de-CH"), "de")
        self.assertEqual(normalize_lang("ru", default="fa"), "fa")
        self.assertEqual(resolve_choice("2"), "fa")
        self.assertEqual(resolve_choice(" nl "), "nl")
        self.assertIsNone(resolve_choice("99"))
        self.assertIsNone(resolve_choice("ru"))

    def test_translation_substitutes_placeholders(self):
        self.assertIn("fa", t("fa", "setup_lang_ok", lang="fa"))
        self.assertEqual(t("en", "status_title", mode="DRY-RUN"), "📡 Status | DRY-RUN")

    def test_installer_language_chooser_matches_catalog(self):
        text = (Path(__file__).resolve().parents[1] / "install.bat").read_text(encoding="utf-8")
        codes = re.findall(r'if "%v%"=="\d+" set "MM_CODE=(\w+)"', text)
        self.assertEqual(codes, [code for code, _ in LANGUAGES])

    def test_english_bot_menu_has_14_commands(self):
        self.assertEqual(len(BOT_COMMANDS), 14)
        self.assertTrue(all(cmd.description.isascii() for cmd in BOT_COMMANDS))

    def test_wizard_uses_translated_keys(self):
        # All keys used by the wizard must exist in every catalog.
        source = (Path(__file__).resolve().parents[1] / "app" / "setup_wizard.py").read_text(encoding="utf-8")
        keys = set(re.findall(r'\.(?:say|ask)\("(\w+)"', source))
        keys |= set(re.findall(r'io\.say\(\s*"(\w+)"', source))
        keys |= set(re.findall(r'hint_key:\s*str\s*=\s*"(\w+)"', source))
        self.assertTrue(keys)
        for code, _ in LANGUAGES:
            cat = load_catalog(code)
            missing = keys - set(cat)
            self.assertFalse(missing, f"Missing wizard keys in {code}: {missing}")

    def test_orchestrator_uses_translated_keys(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "orchestrator.py").read_text(encoding="utf-8")
        keys = set(re.findall(r'"(orch_\w+)"', source))
        self.assertGreaterEqual(len(keys), 14)
        en = load_catalog("en")
        for code, _ in LANGUAGES:
            cat = load_catalog(code)
            self.assertFalse(keys - set(cat), f"Missing orch keys in {code}")

    def test_bot_mode_keys_exist_in_every_catalog(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "bot.py").read_text(encoding="utf-8")
        keys = set(re.findall(r'"((?:mode_|btn_live_)\w+)"', source))
        self.assertTrue(keys)
        for code, _ in LANGUAGES:
            cat = load_catalog(code)
            self.assertFalse(keys - set(cat), f"Missing mode keys in {code}")

    def test_redaction_masks_bot_token(self):
        from app.logging_setup import redact, safe_error

        msg = redact("failed for 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345")
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWXYZ", msg)
        self.assertIn("<bot_token>", msg)
        err = safe_error(RuntimeError("failed for 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"))
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWXYZ", err)


if __name__ == "__main__":
    unittest.main()
