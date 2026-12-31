"""Domain models and enums."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum

from telethon.tl.types import User


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


class AccountStatus(StrEnum):
    ACTIVE = "active"
    COOLDOWN = "cooldown"
    DISCONNECTED = "disconnected"
    ERROR = "error"


class ChatKind(StrEnum):
    SOURCE = "source"
    TARGET = "target"
    BOTH = "both"


class JobKind(StrEnum):
    JOIN = "join"
    COLLECT = "collect"
    MIGRATE = "migrate"
    FULL = "full"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    STOPPED = "stopped"


class ItemStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(slots=True)
class AccountRecord:
    id: int
    phone: str
    session_name: str
    session_string: str | None = None
    status: str = AccountStatus.DISCONNECTED
    flood_until: str | None = None
    last_used_at: str | None = None
    last_add_at: str | None = None
    adds_last_hour: int = 0
    adds_today: int = 0
    hour_window_start: str | None = None
    day_window_start: str | None = None
    created_at: str = field(default_factory=lambda: iso(utcnow()) or "")


@dataclass(slots=True)
class ChatRecord:
    id: int
    entity_id: int
    title: str = ""
    username: str | None = None
    invite_hash: str | None = None
    kind: str = ChatKind.SOURCE
    last_scanned_at: str | None = None
    scan_cursor_id: int = 0
    joined_by: int | None = None
    created_at: str = field(default_factory=lambda: iso(utcnow()) or "")
    collection_authorized: bool = False
    authorization_basis: str | None = None
    authorized_at: str | None = None


@dataclass(slots=True)
class MemberRecord:
    user_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    is_bot: bool = False
    activity_score: int = 0
    last_seen_at: str | None = None
    sources: list[int] = field(default_factory=list)
    collected_at: str | None = None

    @classmethod
    def from_telethon(cls, user: User) -> MemberRecord:
        return cls(
            user_id=user.id,
            username=getattr(user, "username", None),
            first_name=getattr(user, "first_name", None),
            last_name=getattr(user, "last_name", None),
            is_bot=bool(getattr(user, "bot", False)),
        )

    @property
    def display(self) -> str:
        name = self.first_name or "Unknown"
        if self.last_name:
            name += f" {self.last_name}"
        handle = f" @{self.username}" if self.username else ""
        return f"{name}{handle} [{self.user_id}]"
