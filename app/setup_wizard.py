"""Interactive first-run setup wizard for non-technical users (29 languages).

Writes .env safely, validates credentials with Telegram, connects the first
account, registers a source/target, and runs a read-only collection preview.
No secrets are ever echoed back to the terminal or sent to any chat.
"""

from __future__ import annotations

import getpass
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from app.config import ROOT, settings
from app.i18n import normalize_lang, t
from app.logging_setup import get_logger, redact, safe_error
from app.permissions import restrict_private_file
from app.runtime import Runtime

log = get_logger("setup")

API_ID_RE = re.compile(r"^\d{4,12}$")
API_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")
BOT_TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$")

MY_TELEGRAM_URL = "https://my.telegram.org/apps"
BOTFATHER_URL = "https://t.me/BotFather"
USERINFO_URL = "https://t.me/userinfobot"


class WizardIO:
    """Terminal I/O boundary (replaceable in tests)."""

    def __init__(self, lang: str = "en", stdin: Any = None, stdout: Any = None) -> None:
        self.lang = normalize_lang(lang)
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout

    def say(self, key: str, **kwargs: object) -> None:
        self.stdout.write(t(self.lang, key, **kwargs) + "\n")
        self.stdout.flush()

    def line(self, text: str) -> None:
        self.stdout.write(text + "\n")
        self.stdout.flush()

    def ask(self, key: str, *, hidden: bool = False, **kwargs: object) -> str:
        self.stdout.write(t(self.lang, key, **kwargs) + " ")
        self.stdout.flush()
        if hidden:
            return getpass.getpass("").strip()
        line = self.stdin.readline()
        return line.strip() if line else ""


def update_env_file(path: Path, updates: dict[str, str]) -> None:
    """Merge key=value updates into .env while preserving comments and other keys."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                out.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        out.append(line)
    for key, value in updates.items():
        if key not in seen:
            if out and out[-1].strip():
                out.append("")
            out.append(f"{key}={value}")

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".env.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(out) + "\n")
        restrict_private_file(tmp)
        os.replace(tmp, path)
        restrict_private_file(path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def apply_settings(updates: dict[str, str]) -> None:
    """Refresh the in-memory settings so the wizard can use new values immediately."""
    if "API_ID" in updates:
        settings.api_id = int(updates["API_ID"])
    if "API_HASH" in updates:
        settings.api_hash = updates["API_HASH"]
    if "BOT_TOKEN" in updates:
        settings.bot_token = updates["BOT_TOKEN"]
    if "ADMIN_IDS" in updates:
        settings.admin_ids = [int(x.strip()) for x in updates["ADMIN_IDS"].split(",") if x.strip()]


async def verify_bot_token(token: str) -> tuple[bool, str]:
    """Ask Telegram getMe to validate the token; return (ok, bot_username_or_error)."""
    try:
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"https://api.telegram.org/bot{token}/getMe") as resp:
                data = await resp.json()
        if data.get("ok"):
            return True, str(data["result"].get("username") or data["result"].get("first_name") or "OK")
        return False, redact(str(data.get("description") or "Invalid token"))[:160]
    except Exception as exc:
        # Telethon/aiohttp exceptions may embed the request URL (with the bot token).
        return False, redact(f"{type(exc).__name__}: {exc}")[:160]


class SetupWizard:
    def __init__(self, io: WizardIO, rt: Runtime) -> None:
        self.io = io
        self.rt = rt
        self.updates: dict[str, str] = {}
        self.env_path = ROOT / ".env"

    def _save(self) -> None:
        if self.updates:
            update_env_file(self.env_path, self.updates)
            apply_settings(self.updates)
            self.updates = {}

    def _prompt_until_valid(
        self,
        label_key: str,
        validator: Any,
        hint_key: str = "",
        *,
        hidden: bool = False,
    ) -> str:
        while True:
            value = self.io.ask(label_key, hidden=hidden)
            if not value:
                self.io.say("cancelled")
                raise KeyboardInterrupt
            ok, cleaned_or_hint = validator(value)
            if ok:
                return cleaned_or_hint
            self.io.say("invalid", error=t(self.io.lang, cleaned_or_hint))

    @staticmethod
    def _validate_api_id(value: str) -> tuple[bool, str]:
        v = value.strip()
        return (True, v) if API_ID_RE.fullmatch(v) else (False, "hint_id")

    @staticmethod
    def _validate_api_hash(value: str) -> tuple[bool, str]:
        v = value.strip()
        return (True, v) if API_HASH_RE.fullmatch(v) else (False, "hint_hash")

    @staticmethod
    def _validate_bot_token(value: str) -> tuple[bool, str]:
        v = value.strip()
        return (True, v) if BOT_TOKEN_RE.fullmatch(v) else (False, "hint_token")

    @staticmethod
    def _validate_admin_ids(value: str) -> tuple[bool, str]:
        parts = [x.strip() for x in value.replace(";", ",").split(",") if x.strip()]
        if parts and all(p.isdigit() for p in parts):
            return True, ",".join(parts)
        return False, "hint_admin"

    async def run(self) -> int:
        io = self.io
        self.rt.orch.lang = io.lang
        io.say("banner")
        io.say("safety")

        if hasattr(self.rt, "purge_expired_members"):
            self.rt.purge_expired_members()

        # Setup is always read-only: force DRY-RUN even if .env previously had LIVE.
        self.updates["ENABLE_REAL_ACTIONS"] = "false"
        self.updates["OWNED_TARGET_ONLY"] = "true"
        self._save()
        settings.enable_real_actions = False

        io.say("step_api")
        if not settings.api_credentials_ok:
            api_id = self._prompt_until_valid("api_id_prompt", self._validate_api_id)
            api_hash = self._prompt_until_valid("api_hash_prompt", self._validate_api_hash, hidden=True)
            self.updates.update({"API_ID": api_id, "API_HASH": api_hash})
            self._save()
        io.say("api_ok")

        io.say("step_bot")
        if not settings.bot_token_ok:
            token = self._prompt_until_valid("bot_token_prompt", self._validate_bot_token, hidden=True)
            ok, info = await verify_bot_token(token)
            if not ok:
                io.say("bot_verify_warn", info=info)
                # Never persist an unverified token: the bot would fail at every start.
                raise RuntimeError("Bot token verification failed")
            io.say("bot_verified", name=info)
            self.updates["BOT_TOKEN"] = token
            self._save()
        else:
            io.say("bot_already")

        io.say("step_admin")
        if not settings.admin_ids:
            admin_id = self._prompt_until_valid("admin_prompt", self._validate_admin_ids)
            self.updates["ADMIN_IDS"] = admin_id
            self._save()
        io.say("admin_ok")

        if (
            settings.api_credentials_ok
            and hasattr(self.rt.pool, "load_all")
            and not getattr(self.rt.pool, "clients", None)
        ):
            await self.rt.pool.load_all()

        io.say("step_login")
        if not self.rt.db.list_accounts():
            phone = io.ask("phone_prompt")
            if phone:
                try:
                    acc = await self.rt.pool.login(phone)
                    io.say("account_connected", id=acc.id)
                except Exception as exc:
                    io.say("login_failed", error=safe_error(exc))
        else:
            io.say("account_exists")

        io.say("step_source")
        src = io.ask("source_prompt")
        if src:
            try:
                result = await self.rt.orch.add_source(src)
                io.line("   " + result)
            except Exception as exc:
                io.say("source_error", error=safe_error(exc))

        io.say("step_target")
        tgt = io.ask("target_prompt")
        if tgt:
            try:
                result = await self.rt.orch.set_target(tgt)
                io.line("   " + result)
            except Exception as exc:
                io.say("target_error", error=safe_error(exc))

        source_chats = self.rt.db.list_chats("source")
        if source_chats:
            io.say("step_preview")
            if not any(getattr(c, "collection_authorized", False) for c in source_chats):
                io.line(
                    "   Collection preview skipped: authorize a source and record member "
                    "consent before collecting."
                )
            else:
                try:
                    results = await self.rt.orch.collector.collect_all()
                    stats = self.rt.db.member_stats()
                    io.say(
                        "preview_stats",
                        events=sum(r.get("new_events", 0) for r in results),
                        total=stats["total"],
                    )
                except Exception as exc:
                    io.say("preview_failed", error=safe_error(exc))

        io.say("complete")
        return 0


async def run_setup(lang: str = "en", rt: Runtime | None = None) -> int:
    io = WizardIO(lang=lang)
    owns_rt = rt is None
    runtime = rt or Runtime()
    try:
        if owns_rt and settings.api_credentials_ok:
            # Never touch Telethon sessions before real API credentials exist.
            await runtime.pool.load_all()
        wizard = SetupWizard(io, runtime)
        return await wizard.run()
    except KeyboardInterrupt:
        io.say("interrupted")
        return 130
    except RuntimeError as exc:
        io.say("setup_error", error=safe_error(exc))
        return 1
    finally:
        if owns_rt:
            await runtime.stop()
