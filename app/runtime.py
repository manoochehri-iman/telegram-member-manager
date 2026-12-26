"""Shared application lifecycle container."""

from __future__ import annotations

from app.account_manager import AccountPool
from app.config import settings
from app.db import Database
from app.logging_setup import get_logger, setup_logging
from app.orchestrator import Orchestrator
from app.rate_limiter import RateLimiter

log = get_logger("runtime")


class Runtime:
    def __init__(self) -> None:
        setup_logging()
        self.db = Database()
        self.pool = AccountPool(self.db)
        self.limiter = RateLimiter()
        self.orch = Orchestrator(self.db, self.pool, self.limiter)

    async def start(self, require_bot: bool = True) -> int:
        settings.validate_runtime(require_bot=require_bot)
        return await self.pool.load_all()

    async def stop(self) -> None:
        await self.pool.close()
