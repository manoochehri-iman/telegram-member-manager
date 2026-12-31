"""Typed application settings loaded from .env."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

if getattr(sys, "frozen", False):
    # Single-file executable: keep .env, sessions, data and logs next to the exe
    # (not inside PyInstaller's temporary extraction directory).
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent.parent

PLACEHOLDER_API_ID = 123456
PLACEHOLDER_API_HASH = "0123456789abcdef0123456789abcdef"
PLACEHOLDER_BOT_TOKEN_PREFIX = "123456789:AAF"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram API
    api_id: int = 0
    api_hash: str = ""

    # Control bot
    bot_token: str = ""
    admin_ids: list[int] = Field(default_factory=list)

    # Safety
    enable_real_actions: bool = False
    owned_target_only: bool = True

    # Paths
    db_path: str = "data/state.db"
    session_dir: str = "sessions"
    log_dir: str = "logs"

    # Collection
    collect_lookback_days: int = 30
    min_messages: int = 1
    max_messages_per_chat: int = 50_000
    max_active_per_source: int = 0
    join_all_accounts_to_sources: bool = False
    skip_bots: bool = True
    skip_channel_posts: bool = True

    # Rate limiting
    join_delay_seconds: float = 25.0
    add_delay_seconds: float = 6.0
    per_account_add_delay_seconds: float = 12.0
    max_adds_per_account_per_hour: int = 20
    max_adds_per_account_per_day: int = 80
    jitter_seconds: float = 3.0
    peer_flood_cooldown_seconds: int = 1800
    flood_wait_max_sleep: int = 600

    # Data retention (0 = disabled)
    member_retention_days: int = 90

    # Runtime
    log_level: str = "INFO"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: Any,
        env_settings: Any,
        dotenv_settings: Any,
        file_secret_settings: Any,
    ) -> tuple[Any, ...]:
        # Local .env is the authoritative config for a self-hosted deployment:
        # a shell variable left over from earlier must not override /mode off.
        return (init_settings, dotenv_settings, env_settings, file_secret_settings)

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _parse_admin_ids(cls, value: Any) -> Any:
        if value is None or value == "":
            return []
        if isinstance(value, int):
            return [value]
        if isinstance(value, str):
            return [int(x.strip()) for x in value.replace(";", ",").split(",") if x.strip()]
        return value

    @field_validator("collect_lookback_days")
    @classmethod
    def _positive_lookback(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("COLLECT_LOOKBACK_DAYS must be a positive integer")
        return value

    @field_validator("member_retention_days")
    @classmethod
    def _non_negative_retention(cls, value: int) -> int:
        if value < 0:
            raise ValueError("MEMBER_RETENTION_DAYS must be 0 (disabled) or a positive integer")
        return value

    @property
    def db_file(self) -> Path:
        return self._resolve(self.db_path)

    @property
    def session_path(self) -> Path:
        return self._resolve(self.session_dir)

    @property
    def log_path(self) -> Path:
        return self._resolve(self.log_dir)

    @staticmethod
    def _resolve(value: str) -> Path:
        path = Path(value)
        if path.is_absolute():
            return path
        resolved = (ROOT / path).resolve()
        if not resolved.is_relative_to(ROOT.resolve()):
            raise ValueError("Configured path escapes the application directory")
        return resolved

    @property
    def api_credentials_ok(self) -> bool:
        """True only for real-looking API credentials, not .env.example placeholders."""
        return (
            self.api_id > 0
            and self.api_id != PLACEHOLDER_API_ID
            and len(self.api_hash) == 32
            and self.api_hash != PLACEHOLDER_API_HASH
        )

    @property
    def bot_token_ok(self) -> bool:
        return bool(self.bot_token) and not self.bot_token.startswith(PLACEHOLDER_BOT_TOKEN_PREFIX)

    def validate_runtime(self, require_bot: bool = True) -> None:
        """Fail fast when required credentials are missing or still placeholders."""
        missing: list[str] = []
        if not self.api_credentials_ok:
            missing.append("real API_ID / API_HASH (https://my.telegram.org/apps -> Development Tools)")
        if require_bot:
            if not self.bot_token_ok:
                missing.append("BOT_TOKEN (@BotFather)")
            if not self.admin_ids:
                missing.append("ADMIN_IDS (your Telegram numeric user ID)")
        if missing:
            raise RuntimeError("Missing configuration: " + "; ".join(missing))


settings = Settings()
