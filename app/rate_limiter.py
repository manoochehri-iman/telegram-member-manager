"""Global + per-account pacing to stay within Telegram anti-flood limits."""

from __future__ import annotations

import asyncio
import random
import time

from app.config import settings
from app.logging_setup import get_logger

log = get_logger("rate_limiter")


class RateLimiter:
    """Serializes outgoing write actions with configurable gaps and jitter."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._global_next_at = 0.0
        self._account_next_at: dict[int, float] = {}

    async def acquire(self, account_id: int, action: str = "add") -> float:
        """Wait until both global and per-account slots are free. Returns waited seconds."""
        base = (
            settings.join_delay_seconds
            if action == "join"
            else settings.add_delay_seconds
        )
        per_account = (
            settings.join_delay_seconds
            if action == "join"
            else settings.per_account_add_delay_seconds
        )
        async with self._lock:
            now = time.monotonic()
            jitter = random.uniform(0, settings.jitter_seconds)
            start = max(
                now,
                self._global_next_at,
                self._account_next_at.get(account_id, 0.0),
            ) + jitter
            wait = max(0.0, start - now)
            if wait > 0:
                log.debug("pacing account=%s action=%s wait=%.1fs", account_id, action, wait)
                await asyncio.sleep(wait)
            finished = time.monotonic()
            # Global slot starts when we begin the action, not when it finishes.
            self._global_next_at = finished + base
            self._account_next_at[account_id] = finished + per_account
            return wait

    def note_flood(self, account_id: int, seconds: float) -> None:
        """Push back this account's next allowed action after a FloodWait."""
        self._account_next_at[account_id] = time.monotonic() + seconds
