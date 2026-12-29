"""Privacy & safety checks for logs and user-facing error messages."""

from __future__ import annotations

import logging
import unittest

from app.logging_setup import RedactingFilter, redact, safe_error


class SecurityTests(unittest.TestCase):
    def test_redact_masks_secrets_and_phones(self):
        sample = (
            "phone=+989123456789 api_hash=" + "a" * 32
            + " token=123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm"
            + " link=https://t.me/+KxRiTRjp7BU0MDI0"
        )
        out = redact(sample)
        self.assertNotIn("+989123456789", out)
        self.assertNotIn("a" * 32, out)
        self.assertNotIn("123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklm", out)
        self.assertNotIn("KxRiTRjp7BU0MDI0", out)
        self.assertIn("<phone>", out)
        self.assertIn("<api_hash>", out)
        self.assertIn("<bot_token>", out)
        self.assertIn("<invite>", out)

    def test_redacting_filter_applies_to_log_records(self):
        flt = RedactingFilter()
        rec = logging.LogRecord("app.test", logging.INFO, __file__, 1, "login %s", ("+989123456789",), None)
        self.assertTrue(flt.filter(rec))
        self.assertEqual(rec.getMessage(), "login <phone>")

    def test_safe_error_never_leaks_message_body(self):
        err = RuntimeError("connection to +989123456789 with " + "b" * 32)
        self.assertEqual(safe_error(err), "RuntimeError")
        from types import SimpleNamespace

        from telethon.errors import FloodWaitError

        flood = FloodWaitError(request=SimpleNamespace(), capture=42)
        self.assertEqual(safe_error(flood), "flood_wait:42")


if __name__ == "__main__":
    unittest.main()
