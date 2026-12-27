import unittest

from app.config import (
    PLACEHOLDER_API_HASH,
    PLACEHOLDER_API_ID,
    PLACEHOLDER_BOT_TOKEN_PREFIX,
    Settings,
)


class ConfigCredentialTests(unittest.TestCase):
    def test_placeholder_credentials_are_rejected(self):
        cfg = Settings(
            api_id=PLACEHOLDER_API_ID,
            api_hash=PLACEHOLDER_API_HASH,
            bot_token=PLACEHOLDER_BOT_TOKEN_PREFIX + "x" * 32,
            admin_ids=[123],
            _env_file=None,
        )
        self.assertFalse(cfg.api_credentials_ok)
        self.assertFalse(cfg.bot_token_ok)
        with self.assertRaises(RuntimeError) as ctx:
            cfg.validate_runtime()
        self.assertIn("API_ID / API_HASH", str(ctx.exception))
        self.assertIn("BOT_TOKEN", str(ctx.exception))

    def test_real_shaped_credentials_are_accepted(self):
        cfg = Settings(
            api_id=27845123,
            api_hash="a" * 32,
            bot_token="987654321:AAF" + "b" * 33,
            admin_ids=[123],
            _env_file=None,
        )
        self.assertTrue(cfg.api_credentials_ok)
        self.assertTrue(cfg.bot_token_ok)
        cfg.validate_runtime()


if __name__ == "__main__":
    unittest.main()
