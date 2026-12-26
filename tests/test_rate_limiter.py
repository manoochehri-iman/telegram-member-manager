"""Rate limiter pacing tests with a virtual clock (no real waiting)."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.config import settings
from app.rate_limiter import RateLimiter


class RateLimiterTests(unittest.IsolatedAsyncioTestCase):
    async def test_global_and_per_account_spacing(self):
        clock = [0.0]

        async def fake_sleep(seconds: float) -> None:
            clock[0] += seconds

        with (
            patch.object(settings, "jitter_seconds", 0),
            patch.object(settings, "add_delay_seconds", 5),
            patch.object(settings, "per_account_add_delay_seconds", 10),
            patch("app.rate_limiter.time.monotonic", side_effect=lambda: clock[0]),
            patch("app.rate_limiter.asyncio.sleep", side_effect=fake_sleep),
        ):
            rl = RateLimiter()
            await rl.acquire(1, "add")
            self.assertEqual(clock[0], 0.0)
            await rl.acquire(1, "add")
            self.assertEqual(clock[0], 10.0)
            await rl.acquire(2, "add")
            self.assertEqual(clock[0], 15.0)


if __name__ == "__main__":
    unittest.main()
