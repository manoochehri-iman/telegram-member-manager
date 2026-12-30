"""Shared application lifecycle container."""

from __future__ import annotations

from app.account_manager import AccountPool
from app.config import settings
from app.db import Database
from app.logging_setup import get_logger, safe_error, setup_logging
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
        if require_bot:
            self.purge_expired_members()
        return await self.pool.load_all()

    def purge_expired_members(self) -> dict[str, int]:
        """Apply the documented member retention policy (0 disables automatic purge)."""
        days = settings.member_retention_days
        if days <= 0:
            return {"members": 0, "events": 0, "job_items": 0}
        try:
            removed = self.db.purge_expired_members(days)
        except Exception as exc:
            log.warning("retention purge failed: %s", safe_error(exc))
            return {"members": 0, "events": 0, "job_items": 0}
        if removed["members"]:
            log.info(
                "retention purge removed %s members, %s events and %s job items older than %s days",
                removed["members"], removed["events"], removed["job_items"], days,
            )
        return removed

    async def stop(self) -> None:
        await self.pool.close()
