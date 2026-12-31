"""Active-member harvesting from source chats via message-history scanning."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from telethon import errors
from telethon.tl.types import PeerUser

from app.account_manager import AccountPool, FloodStop, classify_error
from app.config import settings
from app.control import is_paused, should_stop, wait_while_paused
from app.db import Database
from app.logging_setup import get_logger
from app.models import AccountRecord, ChatRecord, MemberRecord, utcnow

log = get_logger("collector")
MISSING = object()


class Collector:
    def __init__(self, db: Database, pool: AccountPool) -> None:
        self.db = db
        self.pool = pool

    def _own_user_ids(self) -> set[int]:
        ids: set[int] = set()
        for client in self.pool.clients.values():
            me = getattr(client, "_self_id", None)
            if me:
                ids.add(me)
        return ids

    async def collect_chat(
        self,
        chat: ChatRecord,
        account: AccountRecord,
        lookback_days: int | None = None,
        max_messages: int | None = None,
    ) -> dict[str, Any]:
        if not chat.collection_authorized:
            raise PermissionError("Source chat is not authorized for collection")
        client = self.pool.client(account.id)
        if not client:
            raise RuntimeError(f"Account {account.id} is not connected")
        days = settings.collect_lookback_days if lookback_days is None else lookback_days
        limit = settings.max_messages_per_chat if max_messages is None else max_messages
        if days <= 0 or limit <= 0:
            raise ValueError("lookback_days and max_messages must be positive")
        cutoff = utcnow() - timedelta(days=days)
        own_ids = self._own_user_ids()

        try:
            entity = await client.get_entity(chat.entity_id)
        except ValueError:
            # Entity cache is empty in a fresh process (e.g. after joining by invite).
            # Refresh dialogs to populate it, then resolve by numeric ID again.
            await client.get_dialogs(limit=None)
            entity = await client.get_entity(chat.entity_id)
        cursor = chat.scan_cursor_id
        scanned = 0
        new_events = 0
        skipped_no_consent = 0
        unique_users: set[int] = set()
        sender_cache: dict[int, MemberRecord | None] = {}
        consented_ids = {int(r["user_id"]) for r in self.db.list_consents()}
        if not consented_ids:
            log.info("no active consent records; skipping collection for chat=%s", chat.id)
            return {
                "chat_id": chat.id,
                "title": chat.title,
                "scanned": 0,
                "new_events": 0,
                "skipped_no_consent": 0,
                "unique_users": 0,
                "cursor": cursor,
                "blocked": "no_consent_records",
            }
        cap = settings.max_active_per_source
        known_active = self.db.active_member_count(chat.id) if cap > 0 else 0
        if cap > 0 and known_active >= cap:
            log.info("source cap %s already reached for chat=%s", cap, chat.id)
            return {
                "chat_id": chat.id,
                "title": chat.title,
                "scanned": 0,
                "new_events": 0,
                "skipped_no_consent": 0,
                "unique_users": known_active,
                "cursor": cursor,
            }

        log.info(
            "collecting chat=%s (%s) account=%s cursor=%s lookback=%sd limit=%s",
            chat.entity_id, chat.title, account.id, cursor, days, limit,
        )

        while scanned < limit:
            if should_stop(self.db) or not await wait_while_paused(self.db):
                break
            min_seen: int | None = None
            batch_count = 0
            try:
                async for msg in client.iter_messages(
                    entity,
                    # Messages arrive newest -> oldest; cursor stores the oldest
                    # processed ID, so the next scan must only request older ones.
                    max_id=cursor or None,
                    limit=limit - scanned,
                ):
                    if should_stop(self.db) or is_paused(self.db):
                        break
                    if msg.date is not None and msg.date < cutoff:
                        break
                    scanned += 1
                    batch_count += 1
                    min_seen = msg.id if min_seen is None else min(min_seen, msg.id)

                    # Only real user messages count as activity; skip service/channel posts.
                    if not msg.sender_id or msg.action is not None:
                        continue
                    if settings.skip_channel_posts and not isinstance(msg.from_id, PeerUser):
                        continue
                    uid = msg.sender_id
                    if uid in own_ids:
                        continue
                    # Data minimization: never fetch or persist profiles for users
                    # without an explicit, active consent record.
                    if uid not in consented_ids:
                        skipped_no_consent += 1
                        continue

                    cached = sender_cache.get(uid, MISSING)
                    if cached is MISSING:
                        try:
                            sender = await msg.get_sender()
                            if sender is None or getattr(sender, "deleted", False):
                                # Deleted / deactivated accounts are not valid targets.
                                member = None
                            else:
                                member = (
                                    MemberRecord.from_telethon(sender)
                                    if getattr(sender, "id", None) == uid
                                    else MemberRecord(user_id=uid)
                                )
                        except Exception:
                            member = MemberRecord(user_id=uid)
                        sender_cache[uid] = member
                    else:
                        member = cached

                    if member is None:
                        continue
                    if settings.skip_bots and member.is_bot:
                        continue

                    unique_users.add(uid)
                    try:
                        recorded = self.db.record_event(
                            user_id=uid,
                            chat_db_id=chat.id,
                            message_id=msg.id,
                            message_date=msg.date or utcnow(),
                            account_id=account.id,
                            member=member,
                        )
                    except PermissionError:
                        # Consent was revoked after the scan snapshot was taken.
                        skipped_no_consent += 1
                        continue
                    if recorded:
                        new_events += 1

                    if batch_count % 500 == 0 and min_seen is not None:
                        self.db.update_scan_cursor(chat.id, min_seen)

                    if cap > 0 and known_active + len(unique_users) >= cap:
                        break

                if min_seen is not None:
                    self.db.update_scan_cursor(chat.id, min_seen)
                break

            except errors.PeerFloodError as exc:
                self.pool.mark_flood(account.id, settings.peer_flood_cooldown_seconds, peer_flood=True)
                if min_seen is not None:
                    self.db.update_scan_cursor(chat.id, min_seen)
                raise FloodStop("PeerFlood limit reached; collection stopped") from exc

            except (errors.FloodWaitError, errors.SlowModeWaitError) as exc:
                wait = int(exc.seconds)
                self.pool.mark_flood(account.id, wait)
                if min_seen is not None:
                    self.db.update_scan_cursor(chat.id, min_seen)
                # Any platform rate limit ends the stage: never retry or rotate
                # accounts to continue a restricted operation.
                raise FloodStop(
                    f"FloodWait ({wait}s) while scanning chat={chat.id}; collection stopped"
                ) from exc

        stored = self.db.get_chat(chat.entity_id)
        summary = {
            "chat_id": chat.id,
            "title": chat.title,
            "scanned": scanned,
            "new_events": new_events,
            "skipped_no_consent": skipped_no_consent,
            "unique_users": len(unique_users),
            "cursor": stored.scan_cursor_id if stored else cursor,
        }
        log.info("collected chat=%s: %s", chat.id, summary)
        return summary

    async def collect_all(
        self,
        lookback_days: int | None = None,
        max_messages: int | None = None,
    ) -> list[dict[str, Any]]:
        sources = self.db.list_chats("source")
        if not sources:
            log.warning("no source chats registered")
            return []
        results: list[dict[str, Any]] = []
        for chat in sources:
            if should_stop(self.db) or not await wait_while_paused(self.db):
                break
            if not chat.collection_authorized:
                reason = "source_not_authorized"
                log.warning("collection blocked for chat=%s: %s", chat.id, reason)
                results.append({"chat_id": chat.id, "title": chat.title, "error": reason})
                continue
            acc = self.pool.pick("join")
            if not acc:
                raise RuntimeError("No connected account available for collection")
            try:
                res = await self.collect_chat(chat, acc, lookback_days, max_messages)
                results.append(res)
            except FloodStop as exc:
                reason = str(exc)[:160]
                log.warning("collection stopped for chat=%s: %s", chat.id, reason)
                results.append({"chat_id": chat.id, "title": chat.title, "error": reason})
                break
            except Exception as exc:
                await self.pool.handle_auth_error(acc.id, exc)
                reason = classify_error(exc)
                log.error("collection failed for chat=%s: %s", chat.id, reason)
                results.append({"chat_id": chat.id, "title": chat.title, "error": reason})
        return results
