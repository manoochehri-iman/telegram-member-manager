"""Interactive first-run setup wizard for non-technical users.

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
from app.logging_setup import get_logger
from app.runtime import Runtime

log = get_logger("setup")

API_ID_RE = re.compile(r"^\d{4,12}$")
API_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")
BOT_TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$")

MY_TELEGRAM_URL = "https://my.telegram.org/apps"
BOTFATHER_URL = "https://t.me/BotFather"
USERINFO_URL = "https://t.me/userinfobot"
README_URL = "https://github.com/manoochehri-iman/telegram-member-manager#readme"


class WizardIO:
    """Terminal I/O boundary (replaceable in tests)."""

    def __init__(self, lang: str = "en", stdin: Any = None, stdout: Any = None) -> None:
        self.lang = "fa" if lang.lower().startswith("fa") else "en"
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout

    def say(self, en: str, fa: str = "") -> None:
        self.stdout.write((fa if self.lang == "fa" and fa else en) + "\n")
        self.stdout.flush()

    def ask(self, en: str, fa: str = "", *, hidden: bool = False) -> str:
        prompt = (fa if self.lang == "fa" and fa else en)
        self.stdout.write(prompt + " ")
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
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass  # Windows ignores POSIX mode bits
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
        return False, str(data.get("description") or "Invalid token")
    except Exception as exc:
        return False, type(exc).__name__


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
        en_label: str,
        fa_label: str,
        validator: Any,
        en_hint: str = "",
        fa_hint: str = "",
        *,
        hidden: bool = False,
    ) -> str:
        while True:
            value = self.io.ask(en_label, fa_label, hidden=hidden)
            if not value:
                self.io.say("Setup cancelled.", "لغو شد.")
                raise KeyboardInterrupt
            ok, cleaned_or_error = validator(value)
            if ok:
                return cleaned_or_error
            self.io.say(
                f"Invalid value: {cleaned_or_error}. {en_hint}",
                f"مقدار نامعتبر: {cleaned_or_error}. {fa_hint}",
            )

    @staticmethod
    def _validate_api_id(value: str) -> tuple[bool, str]:
        v = value.strip()
        return (True, v) if API_ID_RE.fullmatch(v) else (False, "use digits only")

    @staticmethod
    def _validate_api_hash(value: str) -> tuple[bool, str]:
        v = value.strip()
        return (True, v) if API_HASH_RE.fullmatch(v) else (False, "must be 32 hexadecimal characters")

    @staticmethod
    def _validate_bot_token(value: str) -> tuple[bool, str]:
        v = value.strip()
        return (True, v) if BOT_TOKEN_RE.fullmatch(v) else (False, "expected <number>:<token> from @BotFather")

    @staticmethod
    def _validate_admin_ids(value: str) -> tuple[bool, str]:
        parts = [x.strip() for x in value.replace(";", ",").split(",") if x.strip()]
        if parts and all(p.isdigit() for p in parts):
            return True, ",".join(parts)
        return False, "enter numeric Telegram user ID(s), comma-separated"

    async def run(self) -> int:
        io = self.io
        io.say(
            "=== Telegram Member Manager — Guided Setup ===",
            "=== راهنمای نصب و راه‌اندازی تلگرام ممبر منیجر ===",
        )
        io.say(
            "Safety: DRY-RUN stays enabled during setup. Nobody is added until you explicitly confirm.",
            "ایمنی: در طول نصب حالت DRY-RUN فعال می‌ماند؛ تا تأیید صریح شما کسی اضافه نمی‌شود.",
        )
        io.say(
            f"1) Telegram API credentials — open {MY_TELEGRAM_URL} -> Development Tools -> Create application",
            f"۱) کلیدهای API تلگرام — باز کنید {MY_TELEGRAM_URL} ← Development Tools ← Create application",
        )
        if not settings.api_credentials_ok:
            api_id = self._prompt_until_valid(
                "   App api_id:", "   App api_id:", self._validate_api_id,
                "Example: 12345", "مثال: ۱۲۳۴۵",
            )
            api_hash = self._prompt_until_valid(
                "   App api_hash (hidden):", "   App api_hash (پنهان):", self._validate_api_hash,
                "", "", hidden=True,
            )
            self.updates.update({"API_ID": api_id, "API_HASH": api_hash})
            self._save()
        io.say("   API credentials: OK", "   کلیدهای API: تأیید شد ✅")

        io.say(
            f"2) Control bot — open {BOTFATHER_URL} and send /newbot",
            f"۲) ربات کنترل — در {BOTFATHER_URL} دستور /newbot را بفرستید",
        )
        if not settings.bot_token_ok:
            token = self._prompt_until_valid(
                "   BOT_TOKEN (hidden):", "   BOT_TOKEN (پنهان):", self._validate_bot_token,
                "", "", hidden=True,
            )
            ok, info = await verify_bot_token(token)
            if not ok:
                io.say(
                    f"   Warning: could not verify token ({info}). Saving it anyway; check later with 'check'.",
                    f"   هشدار: تأیید توکن ممکن نشد ({info}). ذخیره شد؛ بعداً با check بررسی کنید.",
                )
            else:
                io.say(f"   Bot verified: @{info}", f"   ربات تأیید شد: @{info}")
            self.updates["BOT_TOKEN"] = token
            self._save()
        else:
            io.say("   BOT_TOKEN: already configured", "   BOT_TOKEN: از قبل تنظیم است ✅")

        io.say(
            f"3) Your numeric Telegram user ID — see {USERINFO_URL}",
            f"۳) آیدی عددی تلگرام خودتان — از {USERINFO_URL} بگیرید",
        )
        if not settings.admin_ids:
            admin_id = self._prompt_until_valid(
                "   ADMIN_IDS:", "   ADMIN_IDS:", self._validate_admin_ids,
                "Example: 123456789", "مثال: ۱۲۳۴۵۶۷۸۹",
            )
            self.updates["ADMIN_IDS"] = admin_id
            self._save()
        io.say("   Admin ID: OK", "   آیدی ادمین: تأیید شد ✅")

        # Keep live execution off; switching to LIVE is an explicit later step.
        self.updates.setdefault("ENABLE_REAL_ACTIONS", "false")
        self.updates.setdefault("OWNED_TARGET_ONLY", "true")
        self._save()

        io.say(
            "4) Connect your Telegram user account (enter the login code in THIS terminal when asked).",
            "۴) اکانت تلگرام خودتان را وصل کنید (کد ورود را فقط در این ترمینال وارد کنید).",
        )
        if not self.rt.db.list_accounts():
            phone = io.ask("   Phone with country code (or Enter to skip):",
                           "   شماره با کد کشور (یا Enter برای رد شدن):")
            if phone:
                try:
                    acc = await self.rt.pool.login(phone)
                    io.say(f"   Account connected: #{acc.id}", f"   اکانت متصل شد: #{acc.id} ✅")
                except Exception as exc:
                    io.say(f"   Login failed: {exc}", f"   ورود ناموفق بود: {exc}")
        else:
            io.say("   Account already registered.", "   اکانت از قبل ثبت شده است ✅")

        io.say(
            "5) Add a SOURCE group (public @username, invite link, or numeric ID).",
            "۵) یک گروه «منبع» اضافه کنید (@یوزرنیم، لینک دعوت یا ID عددی).",
        )
        src = io.ask("   Source (or Enter to skip):", "   منبع (یا Enter برای رد شدن):")
        if src:
            try:
                result = await self.rt.orch.add_source(src)
                io.say("   " + result, "   " + result)
            except Exception as exc:
                io.say(f"   Source error: {exc}", f"   خطای منبع: {exc}")

        io.say(
            "6) Set your OWN TARGET group (you must be its admin to add members later).",
            "۶) گروه «مقصد» خودتان را تنظیم کنید (برای اضافه‌کردن بعدی، باید ادمین آن باشید).",
        )
        tgt = io.ask("   Target (or Enter to skip):", "   مقصد (یا Enter برای رد شدن):")
        if tgt:
            try:
                result = await self.rt.orch.set_target(tgt)
                io.say("   " + result, "   " + result)
            except Exception as exc:
                io.say(f"   Target error: {exc}", f"   خطای مقصد: {exc}")

        if self.rt.db.list_chats("source"):
            io.say("7) Read-only collection preview (no members added)...",
                   "۷) پیش‌نمایش جمع‌آوری اعضای فعال (بدون اضافه‌کردن کسی)...")
            try:
                results = await self.rt.orch.collector.collect_all()
                stats = self.rt.db.member_stats()
                io.say(
                    f"   Events: {sum(r.get('new_events', 0) for r in results)} | Active members: {stats['total']}",
                    f"   رویدادها: {sum(r.get('new_events', 0) for r in results)} | اعضای فعال: {stats['total']}",
                )
            except Exception as exc:
                io.say(f"   Preview failed: {exc}", f"   پیش‌نمایش ناموفق بود: {exc}")

        io.say(
            "Setup complete! Next:\n"
            "  • Start the bot: .\\.venv\\Scripts\\python.exe -m app  (or .\\run.bat)\n"
            "  • Open Telegram -> your bot -> /start and /setup (step-by-step guided menu)\n"
            "  • Only when ready, set ENABLE_REAL_ACTIONS=true in .env and restart to go LIVE\n"
            f"  • Full documentation: {README_URL}",
            "نصب کامل شد! مراحل بعدی:\n"
            "  • اجرای ربات: .\\.venv\\Scripts\\python.exe -m app  (یا .\\run.bat)\n"
            "  • در تلگرام ← رباتتان ← /start و سپس /setup (راهنمای قدم‌به‌قدم)\n"
            "  • فقط وقتی آماده شدید، در .env گزینه ENABLE_REAL_ACTIONS=true بگذارید و ربات را ریستارت کنید\n"
            f"  • مستندات کامل: {README_URL}",
        )
        return 0


async def run_setup(lang: str = "en", rt: Runtime | None = None) -> int:
    io = WizardIO(lang=lang)
    owns_rt = rt is None
    runtime = rt or Runtime()
    try:
        if owns_rt:
            # Credentials may be filled during the wizard, so do not fail fast here.
            await runtime.pool.load_all()
        wizard = SetupWizard(io, runtime)
        return await wizard.run()
    except KeyboardInterrupt:
        io.say("Interrupted. Progress saved in .env.", "متوقف شد. پیشرفت در .env ذخیره شد.")
        return 130
    finally:
        if owns_rt:
            await runtime.stop()
