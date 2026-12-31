"""Shared application lifecycle container."""

from __future__ import annotations

from app.account_manager import AccountPool
from app.config import ROOT, settings
from app.db import Database
from app.logging_setup import get_logger, redact, safe_error, setup_logging
from app.orchestrator import Orchestrator
from app.permissions import restrict_private_file
from app.rate_limiter import RateLimiter

log = get_logger("runtime")


class Runtime:
    def __init__(self) -> None:
        # The .env file holds API/bot credentials: fail closed if it cannot be
        # restricted to the current OS user before any other local state opens.
        env_file = ROOT / ".env"
        if env_file.exists():
            restrict_private_file(env_file)
        setup_logging()
        self.db = Database()
        self.pool = AccountPool(self.db)
        self.limiter = RateLimiter()
        self.orch = Orchestrator(self.db, self.pool, self.limiter)

    async def start(self, require_bot: bool = True) -> int:
        settings.validate_runtime(require_bot=require_bot)
        self.purge_expired_members()
        return await self.pool.load_all()

    def purge_expired_members(self) -> dict[str, int]:
        """Apply the documented retention policy to all local stores (0 disables)."""
        days = settings.member_retention_days
        if days <= 0:
            return self.db._empty_purge_result()
        try:
            removed = self.db.purge_expired_members(days)
        except Exception as exc:
            log.warning("retention purge failed: %s", safe_error(exc))
            return self.db._empty_purge_result()
        if any(removed.values()):
            log.info(
                "retention purge (>%s days): %s", days, redact(str(removed))[:240]
            )
        return removed

    async def stop(self) -> None:
        await self.pool.close()
