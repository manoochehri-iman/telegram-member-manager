"""End-to-end pipeline orchestration and runtime job control."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from app.account_manager import AccountPool, FloodStop
from app.collector import Collector
from app.config import settings
from app.control import should_stop, wait_while_paused
from app.db import Database
from app.i18n import t
from app.joiner import Joiner, parse_chat_link
from app.logging_setup import get_logger, redact, safe_error
from app.migrator import Migrator
from app.models import ChatKind, JobKind, JobStatus
from app.rate_limiter import RateLimiter

log = get_logger("orchestrator")


def link_for_chat(username: str | None, invite_hash: str | None) -> str | None:
    if invite_hash:
        return f"https://t.me/+{invite_hash}"
    if username:
        return f"@{username}"
    return None


class Orchestrator:
    def __init__(self, db: Database, pool: AccountPool, limiter: RateLimiter) -> None:
        self.db = db
        self.pool = pool
        self.limiter = limiter
        self.joiner = Joiner(db, pool, limiter)
        self.collector = Collector(db, pool)
        self.migrator = Migrator(db, pool, limiter)
        self.active_task: asyncio.Task | None = None
        self.active_job_id: int | None = None
        self.notify: Callable[[str], Awaitable[None]] | None = None
        self.lang: str = "en"
        self._join_errors: list[str] = []

    @property
    def is_running(self) -> bool:
        return self.active_task is not None and not self.active_task.done()

    async def _send(self, text: str) -> None:
        text = redact(text)
        log.info(text)
        if self.notify:
            try:
                await self.notify(text)
            except Exception as exc:
                log.warning("notification failed: %s", exc)

    async def add_source(self, raw_link: str, join_now: bool = True) -> str:
        if self.is_running:
            raise RuntimeError(t(self.lang, "orch_already_running"))
        ref = parse_chat_link(raw_link)
        entity, acc_id = (None, None)
        if join_now:
            entity, acc_id = await self.joiner.join(raw_link, ChatKind.SOURCE)
        else:
            from app.joiner import get_entity_for_ref
            acc = self.pool.pick_any_connected()
            if acc and ref.mode != "invite":
                entity = await get_entity_for_ref(self.pool.client(acc.id), ref)
        if entity is None:
            self.db.add_pending_chat(raw_link.strip(), ChatKind.SOURCE)
            self.db.log_event("WARNING", "source", f"registered pending source {ref.label}")
            return t(self.lang, "orch_source_pending", label=ref.label)
        chat = self.db.upsert_chat(
            entity.id,
            title=getattr(entity, "title", "") or "",
            username=getattr(entity, "username", None),
            invite_hash=ref.value if ref.mode == "invite" else None,
            kind=ChatKind.SOURCE,
            joined_by=acc_id,
        )
        return t(self.lang, "orch_source_added", title=chat.title or ref.label, id=chat.entity_id)

    def _find_registered_chat(self, raw_link: str):
        ref = parse_chat_link(raw_link)
        for chat in self.db.list_chats():
            if ref.mode == "entity_id" and chat.entity_id == int(ref.value):
                return chat
            if ref.mode == "username" and (chat.username or "").lower() == str(ref.value).lower():
                return chat
            if ref.mode == "invite" and chat.invite_hash == str(ref.value):
                return chat
        return None

    def authorize_source(self, raw_link: str, basis: str) -> str:
        """Record explicit authorization for an already-registered source chat."""
        match = self._find_registered_chat(raw_link)
        if match is None:
            raise RuntimeError("Source chat is not registered. Add it first.")
        chat = self.db.authorize_collection(match.entity_id, basis)
        self.db.log_event("INFO", "source", f"collection authorized for chat={chat.id}")
        return f"Collection authorized for {chat.title or chat.entity_id}"

    def revoke_source_authorization(self, raw_link: str) -> str:
        match = self._find_registered_chat(raw_link)
        if match is None:
            raise RuntimeError("Source chat is not registered.")
        self.db.revoke_collection_authorization(match.entity_id)
        self.db.log_event("INFO", "source", f"collection authorization revoked for chat={match.id}")
        return f"Collection authorization revoked for {match.title or match.entity_id}"

    async def _target_admin_ids(self, entity: Any) -> list[int]:
        """Connected accounts that administer ``entity`` (read-only check)."""
        return [
            a.id for a in self.db.list_accounts()
            if self.pool.client(a.id) and await self.pool.check_admin(a.id, entity)
        ]

    async def _ensure_target_owned(self) -> None:
        """Re-check ownership before migration; admin rights can be revoked later."""
        if not settings.owned_target_only:
            return
        target = self.db.get_target_chat()
        if not target:
            return
        for acc in self.db.list_accounts():
            client = self.pool.client(acc.id)
            if not client:
                continue
            try:
                try:
                    entity = await client.get_entity(target.entity_id)
                except ValueError:
                    await client.get_dialogs(limit=None)
                    entity = await client.get_entity(target.entity_id)
            except Exception:
                continue
            if await self.pool.check_admin(acc.id, entity):
                return
        raise RuntimeError(t(self.lang, "orch_target_no_admin"))

    async def set_target(self, raw_link: str) -> str:
        if self.is_running:
            raise RuntimeError(t(self.lang, "orch_already_running"))
        ref = parse_chat_link(raw_link)
        entity, acc_id = await self.joiner.join(raw_link, ChatKind.TARGET)
        if entity is None:
            self.db.add_pending_chat(raw_link.strip(), ChatKind.TARGET)
            raise RuntimeError(t(self.lang, "orch_target_pending"))
        # Validate before touching the existing target, and in DRY-RUN too:
        # ownership must be known before LIVE is ever enabled.
        if settings.owned_target_only and self.pool.pick_any_connected():
            if not await self._target_admin_ids(entity):
                raise RuntimeError(t(self.lang, "orch_target_no_admin"))
        self.db.clear_chat_kind("target")
        chat = self.db.upsert_chat(
            entity.id,
            title=getattr(entity, "title", "") or "",
            username=getattr(entity, "username", None),
            invite_hash=ref.value if ref.mode == "invite" else None,
            kind=ChatKind.TARGET,
            joined_by=acc_id,
        )
        return t(self.lang, "orch_target_set", title=chat.title or ref.label, id=chat.entity_id)

    def _validate_start(
        self,
        kind: JobKind,
        limit: int | None,
        lookback_days: int | None,
    ) -> None:
        """Validate prerequisites before touching any database flag or job row."""
        if settings.enable_real_actions and not settings.api_credentials_ok:
            raise RuntimeError("LIVE mode requires valid API_ID and API_HASH")
        if kind in (JobKind.COLLECT, JobKind.FULL) and lookback_days is not None:
            if isinstance(lookback_days, bool) or not isinstance(lookback_days, int) or lookback_days <= 0:
                raise RuntimeError("lookback_days must be a positive integer")
        if kind in (JobKind.COLLECT, JobKind.FULL):
            if not any(c.collection_authorized for c in self.db.list_chats("source")):
                raise RuntimeError(
                    "No source chat is authorized for collection. Authorize a source "
                    "and record explicit member consent first."
                )
            if not self.db.list_consents():
                raise RuntimeError(
                    "No active member consent records. Record explicit member consent "
                    "before collecting."
                )
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
                raise RuntimeError("limit must be a positive integer")
        if kind in (JobKind.MIGRATE, JobKind.FULL):
            if not self.db.get_target_chat():
                raise RuntimeError("Target group is not configured. Use /settarget <link> first.")
            if not self.db.list_members(
                min_messages=settings.min_messages, require_consent=True
            ):
                raise RuntimeError(
                    "No consenting active members collected yet. Record explicit consent "
                    "for each member before migration."
                )

    def start(
        self,
        kind: JobKind,
        created_by: int | None = None,
        limit: int | None = None,
        lookback_days: int | None = None,
    ) -> int:
        if self.is_running:
            raise RuntimeError(t(self.lang, "orch_already_running"))
        # Fail before creating a job row or resetting pause/stop flags.
        self._validate_start(kind, limit, lookback_days)
        self.db.set_flag("paused", "0")
        self.db.set_flag("stop", "0")
        job_id = self.db.create_job(
            kind,
            {"limit": limit, "lookback_days": lookback_days},
            created_by=created_by,
            status=JobStatus.RUNNING,
        )
        self.active_job_id = job_id
        self.active_task = asyncio.create_task(
            self._execute(job_id, kind, created_by=created_by, limit=limit, lookback_days=lookback_days)
        )
        return job_id

    async def _execute(
        self,
        job_id: int,
        kind: JobKind,
        created_by: int | None = None,
        limit: int | None = None,
        lookback_days: int | None = None,
    ) -> None:
        self.db.update_job(job_id, JobStatus.RUNNING)
        outcome: JobStatus | None = None
        outcome_error: str | None = None
        try:
            await self._send(t(self.lang, "orch_job_started", id=job_id, kind=kind.value))

            if kind in (JobKind.FULL, JobKind.JOIN) and await self._stage_allowed():
                joined = await self._join_sources()
                await self._send(t(self.lang, "orch_joined", count=joined))
                if self._join_errors:
                    outcome = JobStatus.PARTIAL
                    outcome_error = redact("; ".join(self._join_errors))[:160]

            if kind in (JobKind.FULL, JobKind.COLLECT) and await self._stage_allowed():
                results = await self.collector.collect_all(lookback_days=lookback_days)
                total_new = sum(r.get("new_events", 0) for r in results)
                errors = [f"{r['chat_id']}: {r['error']}" for r in results if "error" in r]
                await self._send(
                    t(
                        self.lang, "orch_collect_done",
                        events=total_new, total=self.db.member_stats()["total"],
                    )
                    + (("\n" + t(self.lang, "orch_collect_errors", errors=", ".join(errors))) if errors else "")
                )
                if errors:
                    outcome = JobStatus.PARTIAL
                    outcome_error = redact("; ".join(errors))[:160]
                self._purge_expired_members()

            if kind in (JobKind.FULL, JobKind.MIGRATE) and await self._stage_allowed():
                try:
                    await self._ensure_target_owned()
                    mig_job_id = self.migrator.create_job(limit=limit, created_by=created_by)
                except RuntimeError as exc:
                    # Localized ownership/setup message is safe once redacted;
                    # safe_error() would hide the reason behind a generic class name.
                    reason = redact(str(exc))[:160]
                    await self._send(t(self.lang, "orch_migrate_skipped", error=reason))
                    outcome = JobStatus.FAILED
                    outcome_error = reason
                else:
                    await self._send(t(self.lang, "orch_migrate_started", id=mig_job_id))
                    summary = await self.migrator.run_job(mig_job_id)
                    await self._send(
                        t(
                            self.lang, "orch_migrate_done",
                            id=mig_job_id, done=summary.get("done", 0),
                            skipped=summary.get("skipped", 0), failed=summary.get("failed", 0),
                            status=summary.get("status"),
                        )
                    )
                    sub_status = summary.get("status")
                    if sub_status in (JobStatus.FAILED, JobStatus.PARTIAL, JobStatus.STOPPED):
                        outcome = JobStatus(sub_status)
                        outcome_error = redact(str(summary.get("error") or f"migration {sub_status}"))[:160]

            if self.db.stop_requested:
                self.db.update_job(job_id, JobStatus.STOPPED, "Stopped by operator")
            elif outcome is not None and outcome != JobStatus.COMPLETED:
                self.db.update_job(job_id, outcome, outcome_error)
                await self._send(t(self.lang, "orch_job_failed", id=job_id, error=outcome_error or outcome.value))
            else:
                self.db.update_job(job_id, JobStatus.COMPLETED)
                await self._send(t(self.lang, "orch_job_finished", id=job_id))
        except asyncio.CancelledError:
            self.db.update_job(job_id, JobStatus.STOPPED, "Cancelled")
            raise
        except Exception as exc:
            reason = redact(safe_error(exc))[:160]
            log.error("pipeline job=%s failed: %s", job_id, reason)
            self.db.update_job(job_id, JobStatus.FAILED, reason)
            await self._send(t(self.lang, "orch_job_failed", id=job_id, error=reason))
        finally:
            self.active_task = None
            self.active_job_id = None

    async def _stage_allowed(self) -> bool:
        return not should_stop(self.db) and await wait_while_paused(self.db)

    def _purge_expired_members(self) -> None:
        """Enforce MEMBER_RETENTION_DAYS after collection (0 disables automatic purge)."""
        days = settings.member_retention_days
        if days <= 0:
            return
        try:
            removed = self.db.purge_expired_members(days)
        except Exception as exc:
            log.warning("retention purge failed: %s", safe_error(exc))
            return
        if any(removed.values()):
            log.info(
                "retention purge (>%s days): %s",
                days, redact(str(removed))[:240],
            )

    async def _join_sources(self) -> int:
        if not settings.enable_real_actions:
            return 0
        self._join_errors = []
        count = 0
        flood_stop = False

        # First resolve links that could not be joined during DRY-RUN setup.
        for pending in self.db.list_pending_chats():
            if flood_stop or not settings.enable_real_actions or not await self._stage_allowed():
                break
            try:
                entity, _ = await self.joiner.join(pending["link"], pending["kind"])
                if entity is not None:
                    if pending["kind"] == ChatKind.TARGET:
                        if settings.owned_target_only and not await self._target_admin_ids(entity):
                            log.warning("pending target %s rejected: no connected account is admin", entity.id)
                            continue
                        self.db.clear_chat_kind("target")
                        with self.db.connect() as conn:
                            conn.execute("UPDATE chats SET kind='target' WHERE entity_id=?", (entity.id,))
                    self.db.remove_pending_chat(pending["link"])
                    count += 1
            except FloodStop as exc:
                reason = redact(str(exc))[:160]
                self._join_errors.append(reason)
                log.warning("pending join %s stopped: %s", redact(pending["link"]), reason)
                flood_stop = True
                break
            except Exception as exc:
                reason = safe_error(exc)
                self._join_errors.append(reason)
                log.warning("pending join %s failed: %s", redact(pending["link"]), reason)

        sources = self.db.list_chats("source")
        for chat in sources:
            if flood_stop or not settings.enable_real_actions or not await self._stage_allowed():
                break
            link = link_for_chat(chat.username, chat.invite_hash)
            if not link:
                continue
            try:
                if settings.join_all_accounts_to_sources:
                    for acc in self.db.list_accounts():
                        if not settings.enable_real_actions or not await self._stage_allowed():
                            break
                        if self.pool.client(acc.id):
                            entity, _ = await self.joiner.join(link, ChatKind.SOURCE)
                            if entity is not None:
                                count += 1
                else:
                    entity, _ = await self.joiner.join(link, ChatKind.SOURCE)
                    if entity is not None:
                        count += 1
            except FloodStop as exc:
                reason = redact(str(exc))[:160]
                self._join_errors.append(reason)
                log.warning("join source=%s stopped: %s", chat.entity_id, reason)
                flood_stop = True
                break
            except Exception as exc:
                reason = safe_error(exc)
                self._join_errors.append(reason)
                log.warning("join source=%s failed: %s", chat.entity_id, reason)
        return count

    def pause(self) -> None:
        self.db.set_flag("paused", "1")
        log.info("pause requested")

    def resume(self) -> None:
        self.db.set_flag("paused", "0")
        log.info("resume requested")

    def stop(self) -> None:
        self.db.set_flag("stop", "1")
        self.db.set_flag("paused", "0")
        log.info("stop requested")
