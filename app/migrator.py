"""Resumable member-migration worker with per-account quotas and flood control."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from telethon import errors, functions, utils
from telethon.tl.functions.users import GetUsersRequest
from telethon.tl.types import Channel, InputUser, PeerUser

from app.account_manager import PERMANENT_CHAT_ERRORS, PERMANENT_USER_ERRORS, AccountPool, classify_error
from app.config import settings
from app.db import Database
from app.logging_setup import get_logger
from app.models import JobStatus, ItemStatus, utcnow
from app.rate_limiter import RateLimiter

log = get_logger("migrator")


async def _resolve_input_user(client: Any, user_id: int) -> InputUser:
    """Resolve an InputUser (with access_hash) even when the entity cache is empty."""
    get_input_entity = getattr(client, "get_input_entity", None)
    if get_input_entity is None:
        return InputUser(user_id, 0)
    try:
        entity = await get_input_entity(user_id)
    except (ValueError, TypeError):
        # Telethon unwraps the users vector of users.getUsers into a plain list.
        result = await client(GetUsersRequest([PeerUser(user_id)]))
        users = result if isinstance(result, list) else (getattr(result, "users", None) or [])
        if not users:
            raise ValueError(f"User {user_id} could not be resolved")
        return InputUser(users[0].id, users[0].access_hash)
    return utils.get_input_user(entity)


class Migrator:
    def __init__(self, db: Database, pool: AccountPool, limiter: RateLimiter) -> None:
        self.db = db
        self.pool = pool
        self.limiter = limiter

    def create_job(
        self,
        limit: int | None = None,
        min_messages: int | None = None,
        created_by: int | None = None,
        resume_existing: bool = True,
    ) -> int:
        target = self.db.get_target_chat()
        if not target:
            raise RuntimeError("Target group is not configured. Use /settarget <link> first.")

        if resume_existing and (existing := self.db.find_resumable_migration()):
            import json
            existing_target = json.loads(existing.get("payload") or "{}").get("target_entity_id")
            if existing_target == target.entity_id:
                job_id = int(existing["id"])
                log.info("resuming incomplete migration job=%s", job_id)
                return job_id

        threshold = settings.min_messages if min_messages is None else min_messages
        members = self.db.list_members(min_messages=threshold, require_consent=True)
        if limit is not None and limit > 0:
            members = members[:limit]
        if not members:
            raise RuntimeError(
                "No consenting active members available. Collection requires explicit "
                "consent records; use the consent CLI commands first."
            )

        job_id = self.db.create_job(
            "migrate",
            {"target_entity_id": target.entity_id, "target_title": target.title, "limit": limit},
            created_by=created_by,
        )
        for member in members:
            self.db.add_job_item(job_id, user_id=member.user_id, entity_id=target.entity_id)
        log.info("created migration job=%s with %s members -> %s", job_id, len(members), target.title)
        return job_id

    async def _target_is_owned(self, target_id: int) -> bool:
        """Confirm at migration time that a connected account still administers the target."""
        for acc in self.db.list_accounts():
            client = self.pool.client(acc.id)
            if not client:
                continue
            try:
                try:
                    entity = await client.get_entity(target_id)
                except ValueError:
                    await client.get_dialogs(limit=None)
                    entity = await client.get_entity(target_id)
            except Exception:
                continue
            if await self.pool.check_admin(acc.id, entity):
                return True
        return False

    async def run_job(self, job_id: int) -> dict[str, Any]:
        job = self.db.get_job(job_id)
        if not job:
            raise RuntimeError(f"Job {job_id} not found")
        import json
        payload = json.loads(job["payload"]) if isinstance(job["payload"], str) else (job["payload"] or {})
        target_id = int(payload.get("target_entity_id") or 0)
        if not target_id:
            raise RuntimeError("Job has no target group")

        if not settings.enable_real_actions:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE job_items SET status='skipped', last_error='no_consent' "
                    "WHERE job_id=? AND status IN ('pending','failed','running') AND "
                    "(user_id IS NULL OR user_id NOT IN "
                    "(SELECT user_id FROM consents WHERE revoked_at IS NULL))",
                    (job_id,),
                )
                total = int(conn.execute(
                    "SELECT COUNT(*) FROM job_items WHERE job_id=? "
                    "AND last_error IS NOT 'no_consent'",
                    (job_id,),
                ).fetchone()[0])
                conn.execute(
                    "UPDATE job_items SET status='skipped', last_error='dry_run' "
                    "WHERE job_id=? AND status IN ('pending','failed','running')",
                    (job_id,),
                )
            self.db.update_job(job_id, JobStatus.PARTIAL, "DRY-RUN: no members were added")
            return {
                "job_id": job_id,
                "status": JobStatus.PARTIAL,
                "error": "DRY-RUN: no members were added",
                "dry_run": True,
                "would_add": total,
            }

        if settings.owned_target_only and not await self._target_is_owned(target_id):
            reason = "Target group is not administered by any connected account"
            log.error("job=%s aborted: %s", job_id, reason)
            self.db.update_job(job_id, JobStatus.FAILED, reason)
            return {"job_id": job_id, "status": JobStatus.FAILED, "error": reason}

        self.db.requeue_job_items(job_id)
        self.db.update_job(job_id, JobStatus.RUNNING)
        last_account: int | None = None
        abort_error: str | None = None
        stop_reason: str | None = None
        idle_checks = 0
        no_account_rounds = 0

        while True:
            if not settings.enable_real_actions:
                self.db.requeue_job_items(job_id)
                self.db.update_job(job_id, JobStatus.PARTIAL, "DRY-RUN: real actions disabled")
                log.info("job=%s stopped: DRY-RUN enabled", job_id)
                break

            if self.db.stop_requested:
                self.db.requeue_job_items(job_id)
                stop_reason = "Stopped by operator"
                self.db.update_job(job_id, JobStatus.STOPPED, stop_reason)
                log.info("job=%s stopped by operator", job_id)
                break

            if self.db.pause_requested:
                await asyncio.sleep(2)
                continue

            item = self.db.next_job_item(job_id, utcnow())
            if item is None:
                counts = self.db.job_counts(job_id)
                if counts.get("running", 0) > 0:
                    await asyncio.sleep(1)
                    continue
                if not any(counts.get(s, 0) for s in ("pending", "running")):
                    break  # No work left; terminal failed items must not keep the job alive.
                idle_checks += 1
                # Wait briefly for cooldowns/quotas to free up; don't hang forever.
                if idle_checks > 12:
                    log.warning("job=%s has eligible accounts cooling down or in quota", job_id)
                    break
                await asyncio.sleep(5)
                continue

            idle_checks = 0
            acc = self.pool.pick("add", exclude=last_account if last_account else None)
            if not acc:
                no_account_rounds += 1
                if no_account_rounds > 6:
                    log.warning("job=%s paused: all accounts in cooldown or quota (resumable)", job_id)
                    break
                log.info("no eligible account right now; waiting 20s (%s/6, job=%s)", no_account_rounds, job_id)
                await asyncio.sleep(20)
                continue
            no_account_rounds = 0

            item_id = item["id"]
            user_id = int(item["user_id"])
            if not self.db.has_active_consent(user_id):
                self.db.finish_job_item(item_id, ItemStatus.SKIPPED, "no_consent")
                log.info("item=%s skipped: no active consent", item_id)
                continue
            self.db.claim_job_item(item_id, acc.id)
            last_account = acc.id
            await self.limiter.acquire(acc.id, "add")
            if not settings.enable_real_actions:
                self.db.requeue_job_items(job_id)
                stop_reason = "DRY-RUN: real actions disabled"
                self.db.update_job(job_id, JobStatus.PARTIAL, stop_reason)
                break

            try:
                client = self.pool.client(acc.id)
                if not client:
                    raise RuntimeError("Account disconnected")
                try:
                    entity = await client.get_entity(target_id)
                except ValueError:
                    await client.get_dialogs(limit=None)
                    entity = await client.get_entity(target_id)
                # Both request types require resolved InputUser objects with access_hash,
                # not bare integer IDs (which fail when the entity cache is empty).
                input_user = await _resolve_input_user(client, user_id)
                if isinstance(entity, Channel):
                    await client(functions.channels.InviteToChannelRequest(
                        channel=entity, users=[input_user]
                    ))
                else:
                    # AddChatUserRequest also requires an integer chat_id for basic groups.
                    await client(functions.messages.AddChatUserRequest(
                        chat_id=int(entity.id), user_id=input_user, fwd_limit=0
                    ))
                self.db.finish_job_item(item_id, ItemStatus.DONE)
                self.pool.note_action(acc.id, is_add=True)
                self.db.log_event("INFO", "migrate", f"invite sent via account={acc.id}", {"job": job_id})
            except errors.UserAlreadyParticipantError:
                self.db.finish_job_item(item_id, ItemStatus.DONE)
            except errors.PeerFloodError:
                pool = self.pool
                pool.mark_flood(acc.id, settings.peer_flood_cooldown_seconds, peer_flood=True)
                self.limiter.note_flood(acc.id, settings.peer_flood_cooldown_seconds)
                self.db.finish_job_item(item_id, ItemStatus.PENDING, "peer_flood")
                # Never rotate accounts to continue a PeerFlood-restricted operation.
                stop_reason = "PeerFlood limit; stopping job (resumable)"
                log.warning("peer flood on account=%s, item=%s; job stopped", acc.id, item_id)
                break
            except (errors.FloodWaitError, errors.SlowModeWaitError) as exc:
                wait = int(exc.seconds)
                self.pool.mark_flood(acc.id, wait)
                self.limiter.note_flood(acc.id, wait)
                if wait > settings.flood_wait_max_sleep:
                    self.db.finish_job_item(item_id, ItemStatus.PENDING, f"flood_wait:{wait}", utcnow() + timedelta(seconds=60))
                else:
                    self.db.finish_job_item(item_id, ItemStatus.PENDING, f"flood_wait:{wait}", utcnow() + timedelta(seconds=wait + 2))
                stop_reason = f"FloodWait ({wait}s); stopping job (resumable)"
                log.info("flood wait %ss on account=%s, item=%s; job stopped", wait, acc.id, item_id)
                break
            except PERMANENT_USER_ERRORS as exc:
                reason = classify_error(exc)
                self.db.finish_job_item(item_id, ItemStatus.SKIPPED, reason)
                self.db.exclude_member(user_id, reason)
                log.info("item=%s skipped (%s)", item_id, reason)
            except PERMANENT_CHAT_ERRORS as exc:
                reason = classify_error(exc)
                self.db.finish_job_item(item_id, ItemStatus.FAILED, reason)
                abort_error = f"Target chat error: {reason}"
                log.error("aborting job=%s: %s", job_id, abort_error)
                break
            except Exception as exc:
                await self.pool.handle_auth_error(acc.id, exc)
                reason = classify_error(exc)
                attempts = int(item.get("attempts", 0)) + 1
                if attempts < 3:
                    self.db.finish_job_item(
                        item_id, ItemStatus.PENDING, reason, utcnow() + timedelta(seconds=30 * attempts)
                    )
                else:
                    self.db.finish_job_item(item_id, ItemStatus.FAILED, reason)
                log.warning("item=%s user=%s error=%s (attempt %s)", item_id, user_id, reason, attempts)

        counts = self.db.job_counts(job_id)
        if abort_error:
            status = JobStatus.FAILED
            error = abort_error
        elif self.db.stop_requested:
            status = JobStatus.STOPPED
            error = stop_reason or "Stopped by operator"
        elif stop_reason:
            status = JobStatus.PARTIAL
            error = stop_reason
        elif counts.get("failed", 0) > 0 or counts.get("pending", 0) > 0:
            status = JobStatus.PARTIAL
            error = "Some items remain unfinished"
        else:
            status = JobStatus.COMPLETED
            error = None
        self.db.update_job(job_id, status, error)
        summary = {"job_id": job_id, "status": status, **counts, "error": error}
        log.info("job=%s finished: %s", job_id, summary)
        return summary
