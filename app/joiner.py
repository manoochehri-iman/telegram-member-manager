"""Joining source and target groups via multiple user accounts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from telethon import errors, functions

from app.account_manager import AccountPool, FloodStop, classify_error
from app.config import settings
from app.db import Database
from app.logging_setup import get_logger
from app.models import ChatKind, utcnow
from app.rate_limiter import RateLimiter

log = get_logger("joiner")


@dataclass(slots=True)
class ChatRef:
    mode: str  # "username" | "invite" | "entity_id"
    value: str | int
    raw: str

    @property
    def label(self) -> str:
        if self.mode == "invite":
            return "private invite (hash withheld)"
        if self.mode == "entity_id":
            return f"id:{self.value}"
        return f"@{self.value}"


USERNAME_RE = re.compile(r"^(?:https?://)?(?:www\.)?t\.me/([A-Za-z0-9_]{5,32})/?$")
INVITE_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?t\.me/(?:\+|joinchat/)([A-Za-z0-9_-]{10,})/?$"
)
PHONE_INVITE_RE = re.compile(r"^(?:https?://)?(?:www\.)?t\.me/c/(\d+)/([A-Za-z0-9_-]+)/?$")


def parse_chat_link(raw: str) -> ChatRef:
    text = raw.strip()
    if re.fullmatch(r"-?\d{6,}", text):
        return ChatRef("entity_id", int(text), text)
    if m := INVITE_RE.fullmatch(text):
        return ChatRef("invite", m.group(1), text)
    if m := PHONE_INVITE_RE.fullmatch(text):
        return ChatRef("invite", m.group(2), text)
    if m := USERNAME_RE.fullmatch(text):
        name = m.group(1)
        if name.lower() in ("joinchat", "c"):
            raise ValueError("Incomplete invite link")
        return ChatRef("username", name, text)
    if re.fullmatch(r"@?[A-Za-z0-9_]{5,32}", text):
        return ChatRef("username", text.lstrip("@"), text)
    raise ValueError(f"Unsupported chat reference: {raw}")


def extract_invite_hash(raw: str) -> str | None:
    ref = parse_chat_link(raw)
    return str(ref.value) if ref.mode == "invite" else None


async def get_entity_for_ref(client: Any, ref: ChatRef) -> Any:
    if ref.mode == "username":
        return await client.get_entity(str(ref.value))
    if ref.mode == "entity_id":
        return await client.get_entity(int(ref.value))
    raise ValueError("Private invite links cannot be resolved without joining")


class Joiner:
    def __init__(self, db: Database, pool: AccountPool, limiter: RateLimiter) -> None:
        self.db = db
        self.pool = pool
        self.limiter = limiter

    async def join(self, raw_link: str, kind: str = ChatKind.SOURCE) -> tuple[Any, int | None]:
        """Join a chat using an eligible account. Returns (entity, account_id|None)."""
        ref = parse_chat_link(raw_link)
        if not settings.enable_real_actions:
            log.info("DRY-RUN join skipped: %s (%s)", ref.label, kind)
            acc = self.pool.pick_any_connected()
            if ref.mode != "invite" and acc:
                try:
                    entity = await get_entity_for_ref(self.pool.client(acc.id), ref)
                    self.db.upsert_chat(
                        entity.id,
                        title=getattr(entity, "title", "") or "",
                        username=getattr(entity, "username", None),
                        invite_hash=extract_invite_hash(raw_link),
                        kind=kind,
                    )
                    return entity, None
                except Exception as exc:
                    log.warning("DRY-RUN resolve failed for %s: %s", ref.label, exc)
            return None, None

        for _ in range(max(1, len(self.db.list_accounts()) * 2)):
            acc = self.pool.pick("join")
            if not acc:
                raise RuntimeError("No eligible account available for joining (check cooldowns/quotas)")
            client = self.pool.client(acc.id)
            await self.limiter.acquire(acc.id, "join")
            if not settings.enable_real_actions:
                log.info("DRY-RUN enabled while waiting; join skipped: %s (%s)", ref.label, kind)
                return None, None
            try:
                if ref.mode == "invite":
                    updates = await client(functions.messages.ImportChatInviteRequest(str(ref.value)))
                    chats = getattr(updates, "chats", [])
                    entity = chats[0] if chats else None
                elif ref.mode == "username":
                    try:
                        entity = await client(functions.channels.JoinChannelRequest(str(ref.value)))
                    except errors.UserAlreadyParticipantError:
                        entity = await client.get_entity(str(ref.value))
                else:
                    # Entity IDs alone cannot join a private chat; membership must already exist.
                    try:
                        entity = await client.get_entity(int(ref.value))
                    except ValueError:
                        await client.get_dialogs(limit=None)
                        entity = await client.get_entity(int(ref.value))

                if entity is None:
                    raise RuntimeError("Telegram returned no chat object")

                self.pool.note_action(acc.id)
                self.db.upsert_chat(
                    entity.id,
                    title=getattr(entity, "title", "") or "",
                    username=getattr(entity, "username", None),
                    invite_hash=extract_invite_hash(raw_link),
                    kind=kind,
                    joined_by=acc.id,
                )
                log.info("joined %s (%s) with account=%s", ref.label, getattr(entity, "title", ""), acc.id)
                return entity, acc.id

            except errors.UserAlreadyParticipantError:
                acc_any = self.pool.pick_any_connected()
                if acc_any:
                    try:
                        c = self.pool.client(acc_any.id)
                        if ref.mode == "invite":
                            # Private chats cannot be resolved by username/hash via get_entity;
                            # CheckChatInvite returns ChatInviteAlready.chat for joined members.
                            check = await c(functions.messages.CheckChatInviteRequest(str(ref.value)))
                            entity = getattr(check, "chat", None)
                            if entity is None:
                                raise RuntimeError("Invite is not marked as already joined")
                        else:
                            entity = await get_entity_for_ref(c, ref)
                        self.db.upsert_chat(
                            entity.id,
                            title=getattr(entity, "title", "") or "",
                            username=getattr(entity, "username", None),
                            invite_hash=extract_invite_hash(raw_link),
                            kind=kind,
                            joined_by=acc_any.id,
                        )
                        return entity, acc_any.id
                    except Exception as exc:
                        log.warning("already-participant resolve failed: %s", exc)
                raise

            except (errors.FloodWaitError, errors.SlowModeWaitError) as exc:
                wait = int(exc.seconds)
                self.pool.mark_flood(acc.id, wait)
                self.limiter.note_flood(acc.id, wait)
                # Stop safely instead of rotating accounts to bypass a platform limit.
                raise FloodStop(f"FloodWait ({wait}s) on account={acc.id}; operation stopped") from exc

            except errors.PeerFloodError as exc:
                self.pool.mark_flood(acc.id, settings.peer_flood_cooldown_seconds, peer_flood=True)
                raise FloodStop("PeerFlood limit reached; operation stopped") from exc

            except Exception as exc:
                await self.pool.handle_auth_error(acc.id, exc)
                reason = classify_error(exc)
                log.error("join failed for %s on account=%s: %s", ref.label, acc.id, reason)
                raise

        raise RuntimeError(f"Could not join {ref.label}: no eligible account completed the join")
