"""SQLite persistence layer (WAL mode, idempotent writes, resume-safe jobs)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from app.config import settings
from app.logging_setup import get_logger
from app.permissions import restrict_private_dir, restrict_private_file
from app.models import AccountRecord, ChatRecord, MemberRecord, iso, parse_dt, utcnow

log = get_logger("db")

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phone TEXT NOT NULL UNIQUE,
    session_name TEXT NOT NULL UNIQUE,
    session_string TEXT,
    status TEXT NOT NULL DEFAULT 'disconnected',
    flood_until TEXT,
    last_used_at TEXT,
    last_add_at TEXT,
    adds_last_hour INTEGER NOT NULL DEFAULT 0,
    adds_today INTEGER NOT NULL DEFAULT 0,
    hour_window_start TEXT,
    day_window_start TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    username TEXT,
    invite_hash TEXT,
    kind TEXT NOT NULL DEFAULT 'source',
    last_scanned_at TEXT,
    scan_cursor_id INTEGER NOT NULL DEFAULT 0,
    joined_by INTEGER,
    created_at TEXT NOT NULL,
    collection_authorized INTEGER NOT NULL DEFAULT 0,
    authorization_basis TEXT,
    authorized_at TEXT
);

CREATE TABLE IF NOT EXISTS consents (
    user_id INTEGER PRIMARY KEY,
    granted_at TEXT NOT NULL,
    evidence TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_consents_active ON consents(revoked_at);

CREATE TABLE IF NOT EXISTS backups (
    path TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS members (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    is_bot INTEGER NOT NULL DEFAULT 0,
    activity_score INTEGER NOT NULL DEFAULT 0,
    last_seen_at TEXT,
    sources TEXT NOT NULL DEFAULT '[]',
    collected_at TEXT NOT NULL,
    excluded INTEGER NOT NULL DEFAULT 0,
    exclude_reason TEXT
);

CREATE TABLE IF NOT EXISTS member_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    message_date TEXT NOT NULL,
    account_id INTEGER,
    UNIQUE(user_id, chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_events_chat ON member_events(chat_id);
CREATE INDEX IF NOT EXISTS idx_events_user ON member_events(user_id);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    payload TEXT NOT NULL DEFAULT '{}',
    created_by INTEGER,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS job_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    user_id INTEGER,
    entity_id INTEGER,
    account_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(job_id, user_id, entity_id)
);
CREATE INDEX IF NOT EXISTS idx_items_job_status ON job_items(job_id, status);

CREATE TABLE IF NOT EXISTS pending_chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    link TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'source',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_flags (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    scope TEXT NOT NULL,
    message TEXT NOT NULL,
    extra TEXT
);
CREATE INDEX IF NOT EXISTS idx_activity_ts ON activity_log(ts DESC);
"""


class Database:
    def __init__(self, path: str | None = None) -> None:
        if path is None:
            self.path = settings.db_file
        else:
            p = Path(path)
            self.path = p if p.is_absolute() else settings.db_file.parent.parent / p
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Fail closed before SQLite creates the database and its WAL/SHM sidecars.
        restrict_private_dir(self.path.parent)
        self._init()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            conn.close()

    def _init(self) -> None:
        try:
            with self.connect() as conn:
                check = conn.execute("PRAGMA quick_check").fetchone()[0]
                if check != "ok":
                    raise RuntimeError("Database file failed integrity check")
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise RuntimeError(
                        f"Database schema version {version} is newer than supported {SCHEMA_VERSION}"
                    )
                conn.executescript(SCHEMA)
                # Existing v1 databases predate chat authorization metadata.
                columns = {row["name"] for row in conn.execute("PRAGMA table_info(chats)")}
                for name, ddl in (
                    ("collection_authorized", "INTEGER NOT NULL DEFAULT 0"),
                    ("authorization_basis", "TEXT"),
                    ("authorized_at", "TEXT"),
                ):
                    if name not in columns:
                        conn.execute(f"ALTER TABLE chats ADD COLUMN {name} {ddl}")
                if version < SCHEMA_VERSION:
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        except sqlite3.DatabaseError as exc:
            raise RuntimeError("Database file is corrupt or unreadable") from exc

    def backup(self, dest: str | Path) -> Path:
        """Create a WAL-consistent backup confined to the database directory."""
        target = Path(dest)
        if not target.is_absolute():
            target = self.path.parent / target
        target = target.resolve()
        db_dir = self.path.parent.resolve()
        if target == self.path.resolve():
            raise ValueError("Backup path must differ from the database path")
        if not target.is_relative_to(db_dir):
            raise ValueError("Backup path must stay inside the database directory")
        target.parent.mkdir(parents=True, exist_ok=True)
        restrict_private_dir(target.parent)
        try:
            with self.connect() as src:
                dst = sqlite3.connect(target)
                try:
                    src.backup(dst)
                    if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError("Backup failed integrity check")
                finally:
                    dst.close()
            restrict_private_file(target)
        except Exception:
            # Never leave a partially written or unprotected copy behind.
            for candidate in (target, *(
                target.with_name(target.name + suffix)
                for suffix in ("-wal", "-shm", "-journal")
            )):
                candidate.unlink(missing_ok=True)
            raise
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO backups(path, created_at) VALUES (?, ?) "
                "ON CONFLICT(path) DO UPDATE SET created_at=excluded.created_at",
                (str(target), iso(utcnow()) or ""),
            )
        return target

    @staticmethod
    def _unlink_backups(paths: list[str]) -> None:
        for raw in paths:
            try:
                Path(raw).unlink(missing_ok=True)
            except OSError as exc:
                log.warning("could not delete backup: %s", type(exc).__name__)

    # ── Pending (unresolved / dry-run) chats ─────────────────────────
    def add_pending_chat(self, link: str, kind: str = "source") -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO pending_chats(link, kind, created_at) VALUES (?, ?, ?)",
                (link, kind, iso(utcnow()) or ""),
            )

    def list_pending_chats(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM pending_chats WHERE kind=? ORDER BY id", (kind,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM pending_chats ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    def remove_pending_chat(self, link: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM pending_chats WHERE link=?", (link,))

    # ── Runtime flags ────────────────────────────────────────────────
    def get_flag(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM runtime_flags WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_flag(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO runtime_flags(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    @property
    def pause_requested(self) -> bool:
        return self.get_flag("paused", "0") == "1"

    @property
    def stop_requested(self) -> bool:
        return self.get_flag("stop", "0") == "1"

    # ── Accounts ─────────────────────────────────────────────────────
    @staticmethod
    def _account(row: sqlite3.Row) -> AccountRecord:
        return AccountRecord(**dict(row))

    def add_account(
        self, phone: str, session_name: str, session_string: str | None = None
    ) -> AccountRecord:
        phone = self._normalize_phone(phone)
        now = iso(utcnow()) or ""
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO accounts(phone, session_name, session_string, status, created_at) "
                "VALUES (?, ?, ?, 'active', ?) "
                "ON CONFLICT(phone) DO UPDATE SET "
                "session_name=excluded.session_name, "
                "session_string=COALESCE(excluded.session_string, accounts.session_string), "
                "status='active'",
                (phone, session_name, session_string, now),
            )
        return self.get_account_by_phone(phone)

    @staticmethod
    def _normalize_phone(phone: str) -> str:
        cleaned = "".join(c for c in phone if c.isdigit() or c == "+")
        return cleaned if cleaned.startswith("+") else "+" + cleaned

    def get_account(self, account_id: int) -> AccountRecord | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            return self._account(row) if row else None

    def get_account_by_phone(self, phone: str) -> AccountRecord | None:
        phone = self._normalize_phone(phone)
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE phone=?", (phone,)).fetchone()
            return self._account(row) if row else None

    def list_accounts(self) -> list[AccountRecord]:
        with self.connect() as conn:
            return [self._account(r) for r in conn.execute("SELECT * FROM accounts ORDER BY id")]

    def set_account_status(self, account_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE accounts SET status=? WHERE id=?", (status, account_id))

    def set_session_string(self, account_id: int, session_string: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE accounts SET session_string=? WHERE id=?", (session_string, account_id)
            )

    def set_account_flood(self, account_id: int, until: datetime | None, status: str = "cooldown") -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE accounts SET flood_until=?, status=? WHERE id=?",
                (iso(until), status, account_id),
            )

    def record_account_use(self, account_id: int, is_add: bool = False) -> None:
        """Sliding-window counters for hourly / daily quotas."""
        now = utcnow()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT adds_last_hour, adds_today, hour_window_start, day_window_start "
                "FROM accounts WHERE id=?",
                (account_id,),
            ).fetchone()
            if not row:
                return
            try:
                hour_start = parse_dt(row["hour_window_start"]) if row["hour_window_start"] else None
            except ValueError:
                hour_start = None
            try:
                day_start = parse_dt(row["day_window_start"]) if row["day_window_start"] else None
            except ValueError:
                day_start = None
            hour_active = bool(hour_start) and now - hour_start < timedelta(hours=1)
            day_active = bool(day_start) and now.date() == day_start.date()
            hour_count = row["adds_last_hour"] if hour_active else 0
            day_count = row["adds_today"] if day_active else 0
            if is_add:
                hour_count += 1
                day_count += 1
            conn.execute(
                "UPDATE accounts SET last_used_at=?, last_add_at=CASE WHEN ?=1 THEN ? ELSE last_add_at END, "
                "adds_last_hour=?, adds_today=?, hour_window_start=?, day_window_start=? WHERE id=?",
                (
                    iso(now),
                    1 if is_add else 0,
                    iso(now),
                    hour_count,
                    day_count,
                    iso(hour_start if hour_active else now),
                    iso(day_start if day_active else now),
                    account_id,
                ),
            )

    # ── Chats ────────────────────────────────────────────────────────
    @staticmethod
    def _chat(row: sqlite3.Row) -> ChatRecord:
        return ChatRecord(**dict(row))

    def upsert_chat(
        self,
        entity_id: int,
        title: str = "",
        username: str | None = None,
        invite_hash: str | None = None,
        kind: str = "source",
        joined_by: int | None = None,
    ) -> ChatRecord:
        now = iso(utcnow()) or ""
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO chats(entity_id, title, username, invite_hash, kind, joined_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(entity_id) DO UPDATE SET "
                "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE chats.title END, "
                "username=COALESCE(excluded.username, chats.username), "
                "invite_hash=COALESCE(excluded.invite_hash, chats.invite_hash), "
                "kind=excluded.kind, "
                "joined_by=COALESCE(excluded.joined_by, chats.joined_by)",
                (entity_id, title, username, invite_hash, kind, joined_by, now),
            )
        return self.get_chat(entity_id)

    def get_chat(self, entity_id: int) -> ChatRecord | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM chats WHERE entity_id=?", (entity_id,)).fetchone()
            return self._chat(row) if row else None

    def get_target_chat(self) -> ChatRecord | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM chats WHERE kind IN ('target','both') ORDER BY id LIMIT 1"
            ).fetchone()
            return self._chat(row) if row else None

    def list_chats(self, kind: str | None = None) -> list[ChatRecord]:
        with self.connect() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM chats WHERE kind=? OR kind='both' ORDER BY id", (kind,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM chats ORDER BY id").fetchall()
            return [self._chat(r) for r in rows]

    def clear_kind_for_entity(self, entity_id: int) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE chats SET kind='source' WHERE entity_id=?", (entity_id,))

    def clear_chat_kind(self, kind: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE chats SET kind='source' WHERE kind IN ('target','both')"
                if kind == "target"
                else "UPDATE chats SET kind='target' WHERE kind IN ('source','both')"
            )

    def update_scan_cursor(self, chat_id: int, cursor_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE chats SET scan_cursor_id=?, last_scanned_at=? WHERE id=?",
                (cursor_id, iso(utcnow()), chat_id),
            )

    def authorize_collection(self, entity_id: int, basis: str) -> ChatRecord:
        """Record explicit operator authorization to collect from a source chat."""
        basis = (basis or "").strip()
        if not basis:
            raise ValueError("Authorization basis/evidence must not be empty")
        now = iso(utcnow()) or ""
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE chats SET collection_authorized=1, authorization_basis=?, authorized_at=? "
                "WHERE entity_id=?",
                (basis[:500], now, entity_id),
            )
            if cur.rowcount == 0:
                raise ValueError("Chat is not registered; add the source first")
        chat = self.get_chat(entity_id)
        assert chat is not None
        return chat

    def revoke_collection_authorization(self, entity_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE chats SET collection_authorized=0, authorization_basis=NULL, "
                "authorized_at=NULL WHERE entity_id=?",
                (entity_id,),
            )

    # ── Consent registry ─────────────────────────────────────────────
    def record_consent(self, user_id: int, evidence: str, *, granted_at: datetime | None = None) -> None:
        """Store explicit, attributable consent for one Telegram user ID."""
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            raise ValueError("user_id must be a positive integer")
        evidence = (evidence or "").strip()
        if not evidence:
            raise ValueError("Consent evidence must not be empty")
        when = iso(granted_at or utcnow()) or ""
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO consents(user_id, granted_at, evidence, revoked_at) VALUES (?, ?, ?, NULL) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "granted_at=excluded.granted_at, evidence=excluded.evidence, revoked_at=NULL",
                (user_id, when, evidence[:1000]),
            )

    def revoke_consent(self, user_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE consents SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                (iso(utcnow()), user_id),
            )
            return cur.rowcount > 0

    def has_active_consent(self, user_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM consents WHERE user_id=? AND revoked_at IS NULL", (user_id,)
            ).fetchone()
            return row is not None

    def list_consents(self, *, include_revoked: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            sql = "SELECT * FROM consents"
            if not include_revoked:
                sql += " WHERE revoked_at IS NULL"
            sql += " ORDER BY user_id"
            return [dict(r) for r in conn.execute(sql)]

    # ── Members & events ─────────────────────────────────────────────
    def record_event(
        self,
        user_id: int,
        chat_db_id: int,
        message_id: int,
        message_date: datetime,
        account_id: int | None,
        member: MemberRecord | None = None,
    ) -> bool:
        """Insert a unique activity event and update aggregated member row. Returns True if new."""
        now = iso(utcnow()) or ""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                consent = conn.execute(
                    "SELECT 1 FROM consents WHERE user_id=? AND revoked_at IS NULL",
                    (user_id,),
                ).fetchone()
                if consent is None:
                    raise PermissionError("Explicit consent is required before storing member data")
                cur = conn.execute(
                    "INSERT OR IGNORE INTO member_events"
                    "(user_id, chat_id, message_id, message_date, account_id) VALUES (?, ?, ?, ?, ?)",
                    (user_id, chat_db_id, message_id, iso(message_date), account_id),
                )
                is_new = cur.rowcount > 0
                if not is_new:
                    conn.commit()
                    return False

                if member is not None:
                    conn.execute(
                        "INSERT INTO members(user_id, username, first_name, last_name, is_bot, "
                        "activity_score, last_seen_at, sources, collected_at) "
                        "VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?) "
                        "ON CONFLICT(user_id) DO UPDATE SET "
                        "username=COALESCE(excluded.username, members.username), "
                        "first_name=COALESCE(excluded.first_name, members.first_name), "
                        "last_name=COALESCE(excluded.last_name, members.last_name), "
                        "is_bot=excluded.is_bot, "
                        "activity_score=members.activity_score + 1, "
                        "last_seen_at=MAX(COALESCE(members.last_seen_at,''), excluded.last_seen_at), "
                        "sources=CASE WHEN EXISTS (SELECT 1 FROM json_each(members.sources) WHERE value=?) "
                        "THEN members.sources ELSE json_insert(members.sources, '$[#]', ?) END",
                        (
                            member.user_id,
                            member.username,
                            member.first_name,
                            member.last_name,
                            int(member.is_bot),
                            iso(message_date),
                            json.dumps([chat_db_id]),
                            now,
                            chat_db_id,
                            chat_db_id,
                        ),
                    )
                else:
                    conn.execute(
                        "UPDATE members SET activity_score=activity_score + 1, "
                        "last_seen_at=MAX(COALESCE(last_seen_at,''), ?) WHERE user_id=?",
                        (iso(message_date), user_id),
                    )
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    def list_members(
        self,
        min_messages: int = 1,
        exclude_bots: bool = True,
        include_excluded: bool = False,
        require_consent: bool = False,
    ) -> list[MemberRecord]:
        sql = "SELECT * FROM members WHERE activity_score >= ?"
        params: list[Any] = [min_messages]
        if exclude_bots:
            sql += " AND is_bot = 0"
        if not include_excluded:
            sql += " AND excluded = 0"
        if require_consent:
            sql += (
                " AND EXISTS (SELECT 1 FROM consents c "
                "WHERE c.user_id = members.user_id AND c.revoked_at IS NULL)"
            )
        sql += " ORDER BY activity_score DESC, last_seen_at DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [
                MemberRecord(
                    user_id=r["user_id"],
                    username=r["username"],
                    first_name=r["first_name"],
                    last_name=r["last_name"],
                    is_bot=bool(r["is_bot"]),
                    activity_score=r["activity_score"],
                    last_seen_at=r["last_seen_at"],
                    sources=json.loads(r["sources"] or "[]"),
                    collected_at=r["collected_at"],
                )
                for r in rows
            ]

    def exclude_member(self, user_id: int, reason: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE members SET excluded=1, exclude_reason=? WHERE user_id=?", (reason, user_id)
            )

    @staticmethod
    def _empty_purge_result() -> dict[str, int]:
        return {
            "members": 0, "events": 0, "job_items": 0, "consents": 0,
            "activity_log": 0, "pending_chats": 0, "jobs": 0, "backups": 0,
        }

    def purge_member(self, user_id: int, *, dry_run: bool = False) -> dict[str, int]:
        """Permanently delete one member, related records and managed backups."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = self._empty_purge_result()
                result["members"] = 1 if conn.execute(
                    "SELECT 1 FROM members WHERE user_id=?", (user_id,)
                ).fetchone() is not None else 0
                result["events"] = int(conn.execute(
                    "SELECT COUNT(*) FROM member_events WHERE user_id=?", (user_id,)
                ).fetchone()[0])
                result["job_items"] = int(conn.execute(
                    "SELECT COUNT(*) FROM job_items WHERE user_id=?", (user_id,)
                ).fetchone()[0])
                result["consents"] = int(conn.execute(
                    "SELECT COUNT(*) FROM consents WHERE user_id=?", (user_id,)
                ).fetchone()[0])
                result["activity_log"] = int(conn.execute(
                    "SELECT COUNT(*) FROM activity_log WHERE "
                    "CASE WHEN json_valid(extra) THEN json_extract(extra, '$.user_id') END = ?",
                    (user_id,),
                ).fetchone()[0])
                backup_paths = [
                    r["path"] for r in conn.execute("SELECT path FROM backups")
                ]
                result["backups"] = len(backup_paths)
                if dry_run:
                    conn.rollback()
                    return result
                conn.execute("DELETE FROM members WHERE user_id=?", (user_id,))
                conn.execute("DELETE FROM member_events WHERE user_id=?", (user_id,))
                conn.execute("DELETE FROM job_items WHERE user_id=?", (user_id,))
                conn.execute("DELETE FROM consents WHERE user_id=?", (user_id,))
                conn.execute(
                    "DELETE FROM activity_log WHERE "
                    "CASE WHEN json_valid(extra) THEN json_extract(extra, '$.user_id') END = ?",
                    (user_id,),
                )
                conn.execute("DELETE FROM backups")
                conn.commit()
                self._unlink_backups(backup_paths)
                return result
            except Exception:
                conn.rollback()
                raise

    def purge_expired_members(self, retention_days: int, *, dry_run: bool = False) -> dict[str, int]:
        """Delete stale member data, logs, pending links, jobs and backups."""
        if retention_days <= 0:
            raise ValueError("retention_days must be a positive integer")
        cutoff = iso(utcnow() - timedelta(days=retention_days)) or ""
        # A member collected today from older history must not be purged
        # immediately: retain until both activity and collection are stale.
        stale = "MAX(COALESCE(last_seen_at,''), COALESCE(collected_at,'')) < ?"
        terminal = "('completed','partial','failed','stopped')"
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = self._empty_purge_result()
                result["members"] = int(conn.execute(
                    f"SELECT COUNT(*) FROM members WHERE {stale}", (cutoff,)
                ).fetchone()[0])
                result["events"] = int(conn.execute(
                    f"SELECT COUNT(*) FROM member_events WHERE user_id IN "
                    f"(SELECT user_id FROM members WHERE {stale})", (cutoff,)
                ).fetchone()[0])
                result["job_items"] = int(conn.execute(
                    f"SELECT COUNT(*) FROM job_items WHERE user_id IN "
                    f"(SELECT user_id FROM members WHERE {stale})", (cutoff,)
                ).fetchone()[0])
                result["consents"] = int(conn.execute(
                    f"SELECT COUNT(*) FROM consents WHERE user_id IN "
                    f"(SELECT user_id FROM members WHERE {stale})", (cutoff,)
                ).fetchone()[0])
                old_jobs = conn.execute(
                    f"SELECT id FROM jobs WHERE status IN {terminal} "
                    "AND COALESCE(finished_at, created_at) < ?",
                    (cutoff,),
                ).fetchall()
                old_job_ids = [int(r["id"]) for r in old_jobs]
                result["jobs"] = len(old_job_ids)
                if old_job_ids:
                    placeholders = ",".join("?" for _ in old_job_ids)
                    result["job_items"] += int(conn.execute(
                        f"SELECT COUNT(*) FROM job_items WHERE job_id IN ({placeholders}) "
                        f"AND (user_id IS NULL OR user_id NOT IN "
                        f"(SELECT user_id FROM members WHERE {stale}))",
                        (*old_job_ids, cutoff),
                    ).fetchone()[0])
                result["activity_log"] = int(conn.execute(
                    "SELECT COUNT(*) FROM activity_log WHERE ts < ?", (cutoff,)
                ).fetchone()[0])
                result["pending_chats"] = int(conn.execute(
                    "SELECT COUNT(*) FROM pending_chats WHERE created_at < ?", (cutoff,)
                ).fetchone()[0])
                backup_paths = [
                    r["path"] for r in conn.execute(
                        "SELECT path FROM backups WHERE created_at < ?", (cutoff,)
                    )
                ]
                result["backups"] = len(backup_paths)
                if dry_run:
                    conn.rollback()
                    return result
                conn.execute(
                    f"DELETE FROM member_events WHERE user_id IN "
                    f"(SELECT user_id FROM members WHERE {stale})", (cutoff,)
                )
                conn.execute(
                    f"DELETE FROM job_items WHERE user_id IN "
                    f"(SELECT user_id FROM members WHERE {stale})", (cutoff,)
                )
                conn.execute(
                    f"DELETE FROM consents WHERE user_id IN "
                    f"(SELECT user_id FROM members WHERE {stale})", (cutoff,)
                )
                conn.execute(f"DELETE FROM members WHERE {stale}", (cutoff,))
                if old_job_ids:
                    placeholders = ",".join("?" for _ in old_job_ids)
                    conn.execute(f"DELETE FROM job_items WHERE job_id IN ({placeholders})", old_job_ids)
                    conn.execute(f"DELETE FROM jobs WHERE id IN ({placeholders})", old_job_ids)
                conn.execute("DELETE FROM activity_log WHERE ts < ?", (cutoff,))
                conn.execute("DELETE FROM pending_chats WHERE created_at < ?", (cutoff,))
                conn.execute("DELETE FROM backups WHERE created_at < ?", (cutoff,))
                conn.commit()
                self._unlink_backups(backup_paths)
                return result
            except Exception:
                conn.rollback()
                raise

    def active_member_count(self, chat_db_id: int) -> int:
        """Number of distinct, non-excluded real users seen in one source chat."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(DISTINCT e.user_id) AS n FROM member_events e "
                "JOIN members m ON m.user_id=e.user_id "
                "WHERE e.chat_id=? AND m.is_bot=0 AND m.excluded=0",
                (chat_db_id,),
            ).fetchone()
            return int(row["n"] or 0)

    def member_stats(self) -> dict[str, int]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN is_bot=1 THEN 1 ELSE 0 END) AS bots, "
                "SUM(CASE WHEN excluded=1 THEN 1 ELSE 0 END) AS excluded, "
                "SUM(activity_score) AS events FROM members"
            ).fetchone()
            return {k: (row[k] or 0) for k in ("total", "bots", "excluded", "events")}

    # ── Jobs ─────────────────────────────────────────────────────────
    def create_job(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        created_by: int | None = None,
        status: str = "queued",
    ) -> int:
        now = iso(utcnow()) or ""
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO jobs(kind, status, payload, created_by, created_at, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    kind, status, json.dumps(payload or {}, ensure_ascii=False),
                    created_by, now, now if status == "running" else None,
                ),
            )
            return int(cur.lastrowid)

    def add_job_item(self, job_id: int, user_id: int | None = None, entity_id: int | None = None) -> None:
        now = iso(utcnow()) or ""
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO job_items(job_id, user_id, entity_id, status, updated_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (job_id, user_id, entity_id, now),
            )

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    def find_resumable_migration(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT j.* FROM jobs j WHERE j.kind='migrate' "
                "AND j.status IN ('queued','running','paused','partial','stopped') "
                "AND EXISTS (SELECT 1 FROM job_items i WHERE i.job_id=j.id AND i.status='pending') "
                "ORDER BY j.id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def latest_job(self, status: str | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            if status:
                row = conn.execute(
                    "SELECT * FROM jobs WHERE status=? ORDER BY id DESC LIMIT 1", (status,)
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
            return dict(row) if row else None

    def update_job(self, job_id: int, status: str, error: str | None = None) -> None:
        now = iso(utcnow()) or ""
        with self.connect() as conn:
            started = iso(utcnow()) if status == "running" else None
            conn.execute(
                "UPDATE jobs SET status=?, error=?, "
                "started_at=COALESCE(started_at, ?), "
                "finished_at=CASE WHEN ? IN ('completed','partial','failed','stopped') THEN ? ELSE NULL END "
                "WHERE id=?",
                (status, error, started, status, now, job_id),
            )

    def job_counts(self, job_id: int) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM job_items WHERE job_id=? GROUP BY status", (job_id,)
            ).fetchall()
            counts = {r["status"]: r["n"] for r in rows}
            counts["total"] = sum(counts.values())
            return counts

    def next_job_item(self, job_id: int, now: datetime) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM job_items WHERE job_id=? AND status='pending' "
                "AND (available_at IS NULL OR available_at <= ?) ORDER BY id LIMIT 1",
                (job_id, iso(now)),
            ).fetchone()
            return dict(row) if row else None

    def claim_job_item(self, item_id: int, account_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE job_items SET status='running', account_id=?, attempts=attempts+1, "
                "updated_at=? WHERE id=?",
                (account_id, iso(utcnow()), item_id),
            )

    def finish_job_item(
        self,
        item_id: int,
        status: str,
        error: str | None = None,
        available_at: datetime | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE job_items SET status=?, last_error=?, available_at=?, updated_at=? WHERE id=?",
                (status, error, iso(available_at), iso(utcnow()), item_id),
            )

    def requeue_job_items(self, job_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE job_items SET status='pending', account_id=NULL WHERE job_id=? AND status='running'",
                (job_id,),
            )

    # ── Activity log ─────────────────────────────────────────────────
    def log_event(self, level: str, scope: str, message: str, extra: dict[str, Any] | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO activity_log(ts, level, scope, message, extra) VALUES (?, ?, ?, ?, ?)",
                (iso(utcnow()), level, scope, message, json.dumps(extra, ensure_ascii=False) if extra else None),
            )

    def recent_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM activity_log ORDER BY id DESC LIMIT ?", (limit,)
            )]
