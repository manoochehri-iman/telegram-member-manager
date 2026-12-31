"""Multi-account Telethon session pool, quota tracking and error classification."""

from __future__ import annotations

import asyncio
import itertools
from datetime import timedelta
from pathlib import Path
from typing import Any

from telethon import TelegramClient, errors, functions
from telethon.errors import (
    FloodWaitError,
    PeerFloodError,
    SlowModeWaitError,
)
from telethon.sessions import StringSession

from app.config import settings
from app.db import Database
from app.logging_setup import get_logger
from app.models import AccountRecord, AccountStatus, iso, parse_dt, utcnow
from app.permissions import restrict_private_dir
from app.session_lock import SessionInUseError, SessionLock

log = get_logger("accounts")

# Errors that mean this specific user cannot be invited at all (no retry).
PERMANENT_USER_ERRORS = (
    errors.UserPrivacyRestrictedError,
    errors.UserNotMutualContactError,
    errors.InputUserDeactivatedError,
    errors.UserIdInvalidError,
    errors.UserIsBlockedError,
    errors.UserChannelsTooMuchError,
    errors.UserKickedError,
)

# Errors that mean the target chat cannot accept invites (job-level failure).
PERMANENT_CHAT_ERRORS = (
    errors.ChatAdminRequiredError,
    errors.ChannelInvalidError,
    errors.ChannelPrivateError,
    errors.ChannelTooBigError,
    errors.ChannelTooLargeError,
    errors.ChatTooBigError,
    errors.ChatRestrictedError,
    errors.PeerIdInvalidError,
)


class AccountPool:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.clients: dict[int, TelegramClient] = {}
        self._pending: dict[int, TelegramClient] = {}
        self._connect_locks: dict[int, asyncio.Lock] = {}
        self._session_locks: dict[str, SessionLock] = {}
        self._rr = itertools.cycle([])
        self.lock = asyncio.Lock()

    def _connect_lock(self, account_id: int) -> asyncio.Lock:
        lock = self._connect_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._connect_locks[account_id] = lock
        return lock

    @staticmethod
    async def _disconnect_quietly(client: TelegramClient | None) -> None:
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception:
            pass

    def _session_for(self, acc: AccountRecord):
        settings.session_path.mkdir(parents=True, exist_ok=True)
        restrict_private_dir(settings.session_path)
        if acc.session_string:
            return StringSession(acc.session_string)
        return str(settings.session_path / acc.session_name)

    @staticmethod
    def _lock_key(session: Any) -> str | None:
        return session if isinstance(session, str) else None

    @staticmethod
    def _account_session_key(acc: AccountRecord) -> str | None:
        if acc.session_string:
            return None
        return str(settings.session_path / acc.session_name)

    def _acquire_session_lock(self, key: str) -> bool:
        """Acquire the cross-process session lock; return True only if newly acquired."""
        if key in self._session_locks:
            return False
        lock = SessionLock(key)
        lock.acquire()  # raises SessionInUseError when another process holds it
        self._session_locks[key] = lock
        return True

    def _release_session_lock(self, key: str | None) -> None:
        if not key:
            return
        lock = self._session_locks.pop(key, None)
        if lock is not None:
            lock.release()

    async def connect_account(self, acc: AccountRecord) -> TelegramClient | None:
        async with self._connect_lock(acc.id):
            existing = self.clients.get(acc.id)
            if existing is not None:
                if existing.is_connected():
                    return existing
                # Drop a stale client before constructing its replacement so two
                # clients never share one session file / dict slot.
                self.clients.pop(acc.id, None)
                await self._disconnect_quietly(existing)
                self._release_session_lock(self._account_session_key(acc))

            client: TelegramClient | None = None
            lock_key: str | None = None
            lock_acquired = False
            try:
                session_arg = self._session_for(acc)
                lock_key = self._lock_key(session_arg)
                if lock_key:
                    lock_acquired = self._acquire_session_lock(lock_key)
                client = TelegramClient(
                    session_arg,
                    settings.api_id,
                    settings.api_hash,
                    flood_sleep_threshold=0,  # handle FloodWait ourselves for full control
                    connection_retries=3,
                    retry_delay=2,
                    auto_reconnect=True,
                )
                self._pending[id(client)] = client
                await client.connect()
                if not await client.is_user_authorized():
                    log.warning("account=%s is NOT authorized; run login first", acc.id)
                    self.db.set_account_status(acc.id, AccountStatus.DISCONNECTED)
                    return None
                me = await client.get_me()
                self.clients[acc.id] = client
                self._pending.pop(id(client), None)
                lock_acquired = False  # lock is now owned by the registered client
                status = AccountStatus.ACTIVE
                if acc.status == AccountStatus.COOLDOWN and acc.flood_until:
                    try:
                        if parse_dt(acc.flood_until) > utcnow():
                            status = AccountStatus.COOLDOWN
                    except ValueError:
                        pass
                self.db.set_account_status(acc.id, status)
                log.info("account=%s connected", acc.id)
                return client
            except SessionInUseError as exc:
                # Another process (likely the bot) owns this session: skip without
                # marking the shared account row as broken.
                log.warning("account=%s skipped: %s", acc.id, exc)
                return None
            except Exception as exc:
                log.error("account=%s failed to connect: %s", acc.id, exc)
                # Placeholder/broken API credentials are not a broken session.
                status = AccountStatus.DISCONNECTED if not settings.api_credentials_ok else AccountStatus.ERROR
                self.db.set_account_status(acc.id, status)
                return None
            finally:
                # Also runs on cancellation and on failed construction: never leave
                # a half-connected client open unless it became the active client.
                if client is not None and self.clients.get(acc.id) is not client:
                    self._pending.pop(id(client), None)
                    await self._disconnect_quietly(client)
                if lock_acquired and lock_key:
                    self._release_session_lock(lock_key)

    async def load_all(self) -> int:
        accounts = self.db.list_accounts()
        results = await asyncio.gather(*(self.connect_account(a) for a in accounts))
        active = [a.id for a, c in zip(accounts, results) if c]
        self._rr = itertools.cycle(active)
        log.info("loaded %s/%s accounts", len(active), len(accounts))
        return len(active)

    def client(self, account_id: int) -> TelegramClient | None:
        client = self.clients.get(account_id)
        return client if client and client.is_connected() else None

    def _eligible(self, action: str = "add") -> list[AccountRecord]:
        now = utcnow()
        out: list[AccountRecord] = []
        for acc in self.db.list_accounts():
            flood_until = None
            if acc.flood_until:
                try:
                    flood_until = parse_dt(acc.flood_until)
                except ValueError:
                    flood_until = None
            if flood_until and flood_until > now:
                continue
            # Cooldown recovery must happen before the ACTIVE check: once the
            # flood_until deadline has passed the account is eligible again.
            if acc.status == AccountStatus.COOLDOWN:
                self.db.set_account_status(acc.id, AccountStatus.ACTIVE)
                acc.status = AccountStatus.ACTIVE
            if acc.status != AccountStatus.ACTIVE or not self.client(acc.id):
                continue
            if action == "add":
                if acc.adds_last_hour >= settings.max_adds_per_account_per_hour:
                    continue
                if acc.adds_today >= settings.max_adds_per_account_per_day:
                    continue
            out.append(acc)
        return out

    def pick(self, action: str = "add", exclude: int | None = None) -> AccountRecord | None:
        candidates = self._eligible(action)
        # Never exclude the only available account (e.g. single-account deployments).
        if exclude is not None and len(candidates) > 1:
            candidates = [c for c in candidates if c.id != exclude]
        if not candidates:
            return None
        ids = {c.id for c in candidates}
        for _ in range(len(ids) * 2 + 1):
            try:
                chosen_id = next(self._rr)
            except StopIteration:
                self._rr = itertools.cycle(sorted(ids))
                chosen_id = next(self._rr)
            if chosen_id in ids:
                return next(c for c in candidates if c.id == chosen_id)
        self._rr = itertools.cycle(sorted(ids))
        chosen_id = next(self._rr)
        return next(c for c in candidates if c.id == chosen_id)

    def pick_any_connected(self) -> AccountRecord | None:
        for acc in self.db.list_accounts():
            if self.client(acc.id):
                return acc
        return None

    def mark_flood(self, account_id: int, seconds: int, peer_flood: bool = False) -> None:
        if peer_flood:
            seconds = max(seconds, settings.peer_flood_cooldown_seconds)
        until = utcnow() + timedelta(seconds=seconds)
        self.db.set_account_flood(account_id, until, AccountStatus.COOLDOWN)
        log.warning(
            "account=%s cooldown until %s (%ss, peer_flood=%s)",
            account_id, iso(until), seconds, peer_flood,
        )

    def note_action(self, account_id: int, is_add: bool = False) -> None:
        self.db.record_account_use(account_id, is_add=is_add)

    async def check_admin(self, account_id: int, entity: Any) -> bool:
        client = self.client(account_id)
        if not client:
            return False
        try:
            result = await client(functions.channels.GetParticipantRequest(
                channel=entity, participant="me"
            ))
            cls_name = type(result.participant).__name__
            return cls_name in ("ChannelParticipantCreator", "ChannelParticipantAdmin")
        except (errors.UserNotParticipantError, errors.ChannelInvalidError):
            return False
        except Exception as exc:
            # Basic (non-supergroup) chats carry creator/admin_rights directly on the Chat object.
            from telethon.tl.types import Chat as TlChat
            if isinstance(entity, TlChat):
                rights = getattr(entity, "admin_rights", None)
                return bool(
                    getattr(entity, "creator", False)
                    or (rights is not None and getattr(rights, "invite_users", False))
                )
            await self.handle_auth_error(account_id, exc)
            log.debug("admin-check account=%s failed: %s", account_id, exc)
            return False

    async def handle_auth_error(self, account_id: int, exc: Exception) -> bool:
        """Invalidate an account when Telegram rejects its stored authorization."""
        if not isinstance(exc, errors.UnauthorizedError):
            return False
        self.db.set_account_status(account_id, AccountStatus.DISCONNECTED)
        client = self.clients.pop(account_id, None)
        await self._disconnect_quietly(client)
        acc = self.db.get_account(account_id)
        if acc is not None:
            self._release_session_lock(self._account_session_key(acc))
        log.warning(
            "account=%s is no longer authorized (%s); marked disconnected",
            account_id, type(exc).__name__,
        )
        return True

    # ── Interactive login / session import-export ───────────────────
    async def login(self, phone: str, session_string: str | None = None) -> AccountRecord:
        phone = self.db._normalize_phone(phone)
        existing = self.db.get_account_by_phone(phone)
        session_name = existing.session_name if existing else phone.lstrip("+").replace(" ", "_")
        settings.session_path.mkdir(parents=True, exist_ok=True)
        restrict_private_dir(settings.session_path)
        session = StringSession(session_string) if session_string else str(settings.session_path / session_name)
        lock_key = self._lock_key(session)
        lock_acquired = False
        client: TelegramClient | None = None
        try:
            if lock_key:
                lock_acquired = self._acquire_session_lock(lock_key)
            client = TelegramClient(session, settings.api_id, settings.api_hash, flood_sleep_threshold=0)
            await client.connect()
            if not await client.is_user_authorized():
                await client.start(phone=phone)
            me = await client.get_me()
            real_phone = getattr(me, "phone", None) or phone
            real_phone = self.db._normalize_phone(real_phone)
            export = None
            if isinstance(client.session, StringSession):
                export = client.session.save()
            acc = self.db.add_account(real_phone, session_name, export)
            old_client = self.clients.get(acc.id)
            self.clients[acc.id] = client
            if old_client is not None and old_client is not client:
                await self._disconnect_quietly(old_client)
            lock_acquired = False  # newly registered client keeps the session lock
            self._rr = itertools.cycle(list(self.clients))
            log.info("logged in account=%s", acc.id)
            return acc
        except Exception:
            if client is not None:
                await client.disconnect()
            if lock_acquired and lock_key:
                self._release_session_lock(lock_key)
            raise

    async def export_session_string(self, account_id: int) -> str | None:
        client = self.client(account_id)
        acc = self.db.get_account(account_id)
        if not client or not acc:
            return None
        if acc.session_string:
            return acc.session_string
        session = StringSession()
        old = client.session
        # MemorySession exposes these as read-only properties.
        session.auth_key = old.auth_key
        session._dc_id = old.dc_id
        session._server_address = old.server_address
        session._port = old.port
        # Do not persist an exported StringSession in the database: it stays in
        # memory only and the CLI writes it directly to an owner-only file.
        result = session.save()
        return result

    async def close(self) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for client in list(self.clients.values()) + pending:
            await self._disconnect_quietly(client)
        self.clients.clear()
        for key in list(self._session_locks):
            self._release_session_lock(key)


class FloodStop(RuntimeError):
    """Telegram imposed a rate limit; the whole stage must stop instead of rotating."""


def classify_error(exc: Exception) -> str:
    """Return a short stable reason code for any Telethon RPC error."""
    if isinstance(exc, FloodWaitError):
        return f"flood_wait:{exc.seconds}"
    if isinstance(exc, SlowModeWaitError):
        return f"slow_mode:{exc.seconds}"
    if isinstance(exc, PeerFloodError):
        return "peer_flood"
    for cls in PERMANENT_USER_ERRORS:
        if isinstance(exc, cls):
            return type(exc).__name__
    for cls in PERMANENT_CHAT_ERRORS:
        if isinstance(exc, cls):
            return type(exc).__name__
    if isinstance(exc, errors.InviteHashExpiredError):
        return "invite_hash_expired"
    if isinstance(exc, errors.InviteHashInvalidError):
        return "invite_hash_invalid"
    if isinstance(exc, errors.UserAlreadyParticipantError):
        return "already_participant"
    return type(exc).__name__
