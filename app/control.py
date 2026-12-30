"""Operator pause/stop flags shared across all pipeline stages."""

from __future__ import annotations

import asyncio
from typing import Any


def should_stop(db: Any) -> bool:
    return bool(db.stop_requested)


def is_paused(db: Any) -> bool:
    return bool(db.pause_requested) and not bool(db.stop_requested)


async def wait_while_paused(db: Any, poll: float = 1.0) -> bool:
    """Wait until resumed; return False if stop was requested while paused."""
    while is_paused(db):
        await asyncio.sleep(poll)
    return not should_stop(db)
