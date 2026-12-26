"""Link parsing & error classification tests."""

from __future__ import annotations

import unittest

from telethon.errors import FloodWaitError, PeerFloodError, UserPrivacyRestrictedError

from app.account_manager import classify_error
from app.joiner import parse_chat_link


class LinkParsingTests(unittest.TestCase):
    def test_public_username(self) -> None:
        for raw in ("@mygroup", "https://t.me/mygroup", "t.me/mygroup/"):
            ref = parse_chat_link(raw)
            self.assertEqual(ref.mode, "username")
            self.assertEqual(ref.value, "mygroup")

    def test_private_invite(self) -> None:
        for raw in ("https://t.me/+AbCdEfGhIjKlMnOp", "t.me/joinchat/AbCdEfGhIjKlMnOp"):
            ref = parse_chat_link(raw)
            self.assertEqual(ref.mode, "invite")
            self.assertEqual(ref.value, "AbCdEfGhIjKlMnOp")

    def test_entity_id_and_invalid(self) -> None:
        self.assertEqual(parse_chat_link("-1001234567890").mode, "entity_id")
        with self.assertRaises(ValueError):
            parse_chat_link("not a valid link!!!")


class ErrorClassificationTests(unittest.TestCase):
    def test_classify(self) -> None:
        self.assertEqual(classify_error(FloodWaitError(request=None, capture=42)), "flood_wait:42")
        self.assertEqual(classify_error(PeerFloodError(request=None)), "peer_flood")
        self.assertEqual(
            classify_error(UserPrivacyRestrictedError(request=None)),
            "UserPrivacyRestrictedError",
        )


if __name__ == "__main__":
    unittest.main()
