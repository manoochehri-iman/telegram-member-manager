"""Telegram control panel (aiogram 3) — multilingual, admin-only commands."""

from __future__ import annotations

import asyncio
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandObject
from aiogram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup

from app.account_manager import AccountPool
from app.config import settings
from app.db import Database
from app.i18n import BOT_DEFAULT_LANG, normalize_lang, t
from app.logging_setup import get_logger, redact, safe_error
from app.models import JobKind
from app.orchestrator import Orchestrator
from app.safety import set_live_mode

log = get_logger("bot")

# Telegram's "/" autocomplete menu stays in English (14 commands).
BOT_COMMANDS: list[BotCommand] = [
    BotCommand(command="start", description="Show help and available commands"),
    BotCommand(command="setup", description="Guided setup"),
    BotCommand(command="accounts", description="Accounts & flood/quota status"),
    BotCommand(command="sources", description="Source groups"),
    BotCommand(command="target", description="Target group"),
    BotCommand(command="addsource", description="Add a source"),
    BotCommand(command="settarget", description="Set the target group"),
    BotCommand(command="collect", description="Collect active members"),
    BotCommand(command="migrate", description="Add members to the target"),
    BotCommand(command="run", description="Full pipeline"),
    BotCommand(command="status", description="Current status & job progress"),
    BotCommand(command="pause", description="Pause current job"),
    BotCommand(command="resume", description="Resume paused job"),
    BotCommand(command="report", description="Summary report"),
]


class AdminMiddleware(BaseMiddleware):
    def __init__(self, db: Database) -> None:
        super().__init__()
        self.db = db

    def lang(self, user: Any) -> str:
        flag = self.db.get_flag(f"lang:{user.id}", "") if user else ""
        return normalize_lang(flag, default=BOT_DEFAULT_LANG)

    async def __call__(self, handler: Any, event: Any, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        if not user or user.id not in settings.admin_ids:
            text = t(self.lang(user), "admin_denied")
            if isinstance(event, types.Message):
                await event.answer(text)
            elif isinstance(event, types.CallbackQuery):
                await event.answer(text, show_alert=True)
            return None
        return await handler(event, data)


def mode_badge() -> str:
    return "🟢 LIVE" if settings.enable_real_actions else "🔒 DRY-RUN"


MAX_MESSAGE_LEN = 4096


def split_message(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    """Split text into Telegram-sized chunks, preferring line boundaries."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        candidate = line if not current else current + "\n" + line
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        while len(line) > limit:
            chunks.append(line[:limit])
            line = line[limit:]
        current = line
    if current or not chunks:
        chunks.append(current)
    return chunks


class ControlBot:
    def __init__(self, db: Database, pool: AccountPool, orch: Orchestrator) -> None:
        self.db = db
        self.pool = pool
        self.orch = orch
        self.bot = Bot(token=settings.bot_token)
        self.dp = Dispatcher()
        # Serializes state-changing setup actions so a double click cannot run two.
        self._action_lock = asyncio.Lock()
        self.dp.message.middleware(AdminMiddleware(db))
        self.dp.callback_query.middleware(AdminMiddleware(db))
        self._register()

        async def notify(text: str) -> None:
            for admin_id in settings.admin_ids:
                for chunk in split_message(text):
                    try:
                        await self.bot.send_message(admin_id, chunk)
                    except Exception as exc:
                        log.warning("notify admin=%s failed: %s", admin_id, exc)
                        break

        self.orch.notify = notify
        self.orch.lang = self._lang(settings.admin_ids[0] if settings.admin_ids else None)

    def _lang(self, user_id: int | None) -> str:
        flag = self.db.get_flag(f"lang:{user_id}", "") if user_id else ""
        return normalize_lang(flag, default=BOT_DEFAULT_LANG)

    def _tr(self, user_id: int | None, key: str, **kwargs: object) -> str:
        return t(self._lang(user_id), key, **kwargs)

    # ── Guided in-bot onboarding ─────────────────────────────────────
    def _setup_keyboard(self, lang: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text=t(lang, "btn_status"), callback_data="setup:status"),
                InlineKeyboardButton(text=t(lang, "btn_source"), callback_data="setup:source"),
            ],
            [
                InlineKeyboardButton(text=t(lang, "btn_target"), callback_data="setup:target"),
                InlineKeyboardButton(text=t(lang, "btn_collect"), callback_data="setup:collect"),
            ],
            [
                InlineKeyboardButton(text=t(lang, "btn_live"), callback_data="setup:live"),
                InlineKeyboardButton(text=t(lang, "btn_lang"), callback_data="setup:lang"),
            ],
            [
                InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="setup:cancel"),
            ],
        ])

    def _setup_status_text(self, lang: str) -> str:
        accounts = self.db.list_accounts()
        online = sum(1 for a in accounts if self.pool.client(a.id))
        sources = self.db.list_chats("source")
        target = self.db.get_target_chat()
        stats = self.db.member_stats()
        return (
            t(lang, "setup_title", mode=mode_badge())
            + "\n\n"
            + t(
                lang, "setup_status",
                online=online, total=len(accounts), sources=len(sources),
                target=target.title if target else t(lang, "not_set"),
                members=stats["total"],
            )
            + ("" if online else t(lang, "no_account_hint") + "\n")
        )

    def _mode_keyboard(self, lang: str, enabled: bool) -> InlineKeyboardMarkup:
        rows = []
        if enabled:
            rows.append([InlineKeyboardButton(text=t(lang, "btn_live_off"), callback_data="mode:off")])
        else:
            rows.append([InlineKeyboardButton(text=t(lang, "btn_live_on"), callback_data="mode:confirm")])
        rows.append([InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="mode:cancel")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def _setup_reply(
        self,
        event: types.Message | types.CallbackQuery,
        text: str,
        step: str | None = None,
        *,
        lang: str | None = None,
    ) -> None:
        if step is not None:
            self.db.set_flag("setup_step", step)
        user_id = event.from_user.id if event.from_user else None
        code = lang or self._lang(user_id)
        markup = self._setup_keyboard(code)
        if isinstance(event, types.CallbackQuery):
            await event.answer()
            await event.message.answer(text, reply_markup=markup)
        else:
            await event.answer(text, reply_markup=markup)

    def _register(self) -> None:
        dp = self.dp

        @dp.message(Command("start", "help"))
        async def cmd_help(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            text = "\n".join([
                t(lang, "bot_title", mode=mode_badge()),
                "",
                t(lang, "bot_help_intro"),
                t(lang, "bot_help_body"),
                t(
                    lang, "bot_help_settings",
                    days=settings.collect_lookback_days,
                    delay=settings.add_delay_seconds,
                    cap=settings.max_adds_per_account_per_hour,
                ),
            ])
            await msg.answer(text)

        @dp.message(Command("lang"))
        async def cmd_lang(msg: types.Message, command: CommandObject) -> None:
            uid = msg.from_user.id if msg.from_user else None
            lang = self._lang(uid)
            code = normalize_lang(command.args or "", default="")
            if not code:
                await msg.answer(t(lang, "setup_lang_ask"))
                return
            self.db.set_flag(f"lang:{uid}", code)
            if uid in settings.admin_ids:
                self.orch.lang = code
            await msg.answer(t(code, "setup_lang_ok", lang=code))

        @dp.message(Command("mode"))
        async def cmd_mode(msg: types.Message, command: CommandObject) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            arg = (command.args or "").strip().lower()
            if arg in ("on", "live", "enable"):
                text = t(lang, "mode_on_ask") + "\n\n" + t(lang, "mode_title", mode=mode_badge())
                await msg.answer(text, reply_markup=self._mode_keyboard(lang, settings.enable_real_actions))
            elif arg in ("off", "dry", "dryrun", "dry-run", "disable"):
                set_live_mode(False)
                await msg.answer(t(lang, "mode_off_ok"))
            else:
                await msg.answer(t(lang, "mode_title", mode=mode_badge()) + "\n" + t(lang, "mode_usage"))

        @dp.callback_query(F.data.startswith("mode:"))
        async def cb_mode(cq: types.CallbackQuery) -> None:
            lang = self._lang(cq.from_user.id if cq.from_user else None)
            action = (cq.data or "").split(":", 1)[-1]
            if action == "confirm":
                set_live_mode(True)
                text = t(lang, "mode_on_ok")
            elif action == "off":
                set_live_mode(False)
                text = t(lang, "mode_off_ok")
            else:
                text = t(lang, "mode_title", mode=mode_badge())
            await cq.answer()
            await cq.message.answer(text)

        @dp.message(Command("status"))
        async def cmd_status(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            lines = [t(lang, "status_title", mode=mode_badge())]
            yes = t(lang, "bool_yes")
            no = t(lang, "bool_no")
            lines.append(t(lang, "status_running", val=yes if self.orch.is_running else no))
            lines.append(t(lang, "status_paused", val=yes if self.db.pause_requested else no))
            job = self.db.latest_job()
            if job:
                counts = self.db.job_counts(job["id"])
                lines.append(
                    t(
                        lang, "status_job",
                        id=job["id"], kind=job["kind"], status=job["status"],
                        done=counts.get("done", 0), skipped=counts.get("skipped", 0),
                        pending=counts.get("pending", 0), failed=counts.get("failed", 0),
                        total=counts["total"],
                    )
                )
                if job.get("error"):
                    lines.append(t(lang, "status_error", error=redact(job["error"])[:160]))
            stats = self.db.member_stats()
            lines.append(
                t(
                    lang, "status_members",
                    total=stats["total"], bots=stats["bots"],
                    excluded=stats["excluded"], events=stats["events"],
                )
            )
            await msg.answer("\n".join(lines))

        @dp.message(Command("accounts"))
        async def cmd_accounts(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            accounts = self.db.list_accounts()
            if not accounts:
                await msg.answer(t(lang, "accounts_none"))
                return
            lines = [t(lang, "accounts_title")]
            for a in accounts:
                connected = (
                    t(lang, "account_online")
                    if self.pool.client(a.id)
                    else t(lang, "account_offline")
                )
                lines.append(
                    f"#{a.id} {redact(a.phone)} | {a.status} ({connected}) | "
                    f"today={a.adds_today} 1h={a.adds_last_hour} | flood_until={a.flood_until or '-'}"
                )
            for chunk in split_message("\n".join(lines)):
                await msg.answer(chunk)

        @dp.message(Command("sources"))
        async def cmd_sources(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            chats = self.db.list_chats("source")
            if not chats:
                await msg.answer(t(lang, "sources_none"))
                return
            lines = [t(lang, "sources_title")]
            for c in chats:
                lines.append(
                    f"#{c.id} {c.title or c.entity_id} | @{c.username or '-'} | "
                    f"last_scan={c.last_scanned_at or '-'} | cursor={c.scan_cursor_id}"
                )
            pending = self.db.list_pending_chats()
            if pending:
                lines.append(t(lang, "sources_pending"))
                for p in pending:
                    lines.append(f"  {redact(p['link'])} ({p['kind']})")
            for chunk in split_message("\n".join(lines)):
                await msg.answer(chunk)

        @dp.message(Command("target"))
        async def cmd_target(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            target = self.db.get_target_chat()
            if not target:
                await msg.answer(t(lang, "target_none"))
                return
            await msg.answer(
                f"🎯 {target.title or target.entity_id} | id={target.entity_id} | "
                f"@{target.username or '-'}"
            )

        @dp.message(Command("addsource"))
        async def cmd_add_source(msg: types.Message, command: CommandObject) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            if not command.args:
                await msg.answer(t(lang, "usage_addsource"))
                return
            self.orch.lang = lang
            if self.orch.is_running or self._action_lock.locked():
                await msg.answer(t(lang, "warn_prefix", error=t(lang, "orch_already_running")))
                return
            async with self._action_lock:
                await msg.answer(t(lang, "processing_source"))
                try:
                    result = await self.orch.add_source(command.args.strip())
                    await msg.answer(result)
                except Exception as exc:
                    await msg.answer(t(lang, "err_prefix", error=safe_error(exc)))

        @dp.message(Command("settarget"))
        async def cmd_set_target(msg: types.Message, command: CommandObject) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            if not command.args:
                await msg.answer(t(lang, "usage_settarget"))
                return
            self.orch.lang = lang
            if self.orch.is_running or self._action_lock.locked():
                await msg.answer(t(lang, "warn_prefix", error=t(lang, "orch_already_running")))
                return
            async with self._action_lock:
                await msg.answer(t(lang, "processing_target"))
                try:
                    result = await self.orch.set_target(command.args.strip())
                    await msg.answer(result)
                except Exception as exc:
                    await msg.answer(t(lang, "err_prefix", error=safe_error(exc)))

        @dp.message(Command("collect"))
        async def cmd_collect(msg: types.Message, command: CommandObject) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            days = None
            if command.args:
                try:
                    days = int(command.args.strip())
                except ValueError:
                    await msg.answer(t(lang, "days_int"))
                    return
            self.orch.lang = lang
            try:
                job_id = self.orch.start(JobKind.COLLECT, created_by=msg.from_user.id, lookback_days=days)
                await msg.answer(t(lang, "collect_started", id=job_id))
            except RuntimeError as exc:
                await msg.answer(t(lang, "warn_prefix", error=safe_error(exc)))

        @dp.message(Command("migrate", "run"))
        async def cmd_migrate(msg: types.Message, command: CommandObject) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            limit = None
            if command.args:
                try:
                    limit = int(command.args.strip())
                except ValueError:
                    await msg.answer(t(lang, "limit_int"))
                    return
            kind = JobKind.MIGRATE if msg.text.startswith("/migrate") else JobKind.FULL
            self.orch.lang = lang
            try:
                job_id = self.orch.start(kind, created_by=msg.from_user.id, limit=limit)
                await msg.answer(t(lang, "migrate_started", kind=kind.value, id=job_id))
            except RuntimeError as exc:
                await msg.answer(t(lang, "warn_prefix", error=safe_error(exc)))

        @dp.message(Command("pause"))
        async def cmd_pause(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            self.orch.pause()
            await msg.answer(t(lang, "pause_done"))

        @dp.message(Command("resume"))
        async def cmd_resume(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            self.orch.resume()
            await msg.answer(t(lang, "resume_done"))

        @dp.message(Command("stop"))
        async def cmd_stop(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            self.orch.stop()
            await msg.answer(t(lang, "stop_done"))

        @dp.message(Command("report"))
        async def cmd_report(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            stats = self.db.member_stats()
            jobs = self.db.list_jobs(10)
            lines = [
                t(lang, "report_title", mode=mode_badge()),
                t(lang, "report_members", stats=stats),
                t(lang, "report_jobs"),
            ]
            for j in jobs:
                lines.append(f"  #{j['id']} {j['kind']}: {j['status']} ({j['created_at']})")
            for chunk in split_message("\n".join(lines)):
                await msg.answer(chunk)

        @dp.message(Command("setup"))
        async def cmd_setup(msg: types.Message) -> None:
            lang = self._lang(msg.from_user.id if msg.from_user else None)
            await self._setup_reply(msg, self._setup_status_text(lang), step="idle", lang=lang)

        @dp.callback_query(F.data.startswith("setup:"))
        async def cb_setup(cq: types.CallbackQuery) -> None:
            lang = self._lang(cq.from_user.id if cq.from_user else None)
            action = (cq.data or "").split(":", 1)[-1]
            if action == "status":
                await self._setup_reply(cq, self._setup_status_text(lang), step="idle", lang=lang)
            elif action == "source":
                await self._setup_reply(cq, t(lang, "setup_ask_source"), step="source", lang=lang)
            elif action == "target":
                await self._setup_reply(cq, t(lang, "setup_ask_target"), step="target", lang=lang)
            elif action == "lang":
                self.db.set_flag("setup_step", "lang")
                await self._setup_reply(cq, t(lang, "setup_lang_ask"), step="lang", lang=lang)
            elif action == "collect":
                if self.orch.is_running or self._action_lock.locked():
                    await cq.answer()
                    await self._setup_reply(
                        cq,
                        t(lang, "warn_prefix", error=t(lang, "orch_already_running")),
                        step="idle", lang=lang,
                    )
                    return
                sources = self.db.list_chats("source")
                if not sources:
                    await self._setup_reply(cq, t(lang, "setup_need_source"), step="idle", lang=lang)
                    return
                if not any(c.collection_authorized for c in sources):
                    await self._setup_reply(
                        cq,
                        t(lang, "warn_prefix", error="source not authorized for collection"),
                        step="idle", lang=lang,
                    )
                    return
                async with self._action_lock:
                    try:
                        results = await self.orch.collector.collect_all()
                        stats = self.db.member_stats()
                        events = sum(r.get("new_events", 0) for r in results)
                        text = t(lang, "setup_preview", events=events, total=stats["total"])
                    except Exception as exc:
                        text = t(lang, "warn_prefix", error=safe_error(exc))
                await self._setup_reply(cq, text, step="idle", lang=lang)
            elif action == "live":
                self.db.set_flag("setup_step", "idle")
                text = t(lang, "setup_live") + "\n\n" + t(lang, "mode_title", mode=mode_badge())
                await cq.answer()
                await cq.message.answer(text, reply_markup=self._mode_keyboard(lang, settings.enable_real_actions))
            elif action == "cancel":
                await self._setup_reply(cq, t(lang, "setup_closed"), step="", lang=lang)
            else:
                # Stale/unknown setup button: always answer the callback with a controlled message.
                await self._setup_reply(cq, t(lang, "setup_closed"), step="", lang=lang)

        @dp.message(F.text)
        async def setup_text(msg: types.Message) -> None:
            # Runs only after all command handlers; consumes replies inside guided setup.
            uid = msg.from_user.id if msg.from_user else None
            lang = self._lang(uid)
            step = self.db.get_flag("setup_step", "")
            if step not in ("source", "target", "lang"):
                return
            text = (msg.text or "").strip()
            if text in ("/skip", "/cancel", t(lang, "btn_cancel")):
                await self._setup_reply(msg, t(lang, "setup_skipped"), step="idle", lang=lang)
                return
            if step == "lang":
                code = normalize_lang(text, default="")
                if not code:
                    await self._setup_reply(msg, t(lang, "setup_bad_lang"), step="lang", lang=lang)
                    return
                self.db.set_flag(f"lang:{uid}", code)
                if uid in settings.admin_ids:
                    self.orch.lang = code
                self.db.set_flag("setup_step", "idle")
                await self._setup_reply(msg, t(code, "setup_lang_ok", lang=code), step="idle", lang=code)
                return
            self.orch.lang = lang
            if self.orch.is_running or self._action_lock.locked():
                await self._setup_reply(
                    msg,
                    t(lang, "warn_prefix", error=t(lang, "orch_already_running")),
                    step=step, lang=lang,
                )
                return
            async with self._action_lock:
                try:
                    result = (
                        await self.orch.add_source(text)
                        if step == "source"
                        else await self.orch.set_target(text)
                    )
                    next_step = "target" if step == "source" else "idle"
                    await self._setup_reply(
                        msg, f"{result}\n\n{t(lang, 'setup_next')}", step=next_step, lang=lang
                    )
                except Exception as exc:
                    await self._setup_reply(
                        msg, t(lang, "setup_error", error=safe_error(exc)), step=step, lang=lang
                    )

    async def run(self) -> None:
        log.info("starting control bot")
        try:
            try:
                await self.bot.set_my_commands(BOT_COMMANDS)
            except Exception as exc:
                log.warning("set_my_commands skipped: %s", safe_error(exc))
            await self.dp.start_polling(self.bot, allowed_updates=dp_allowed())
        finally:
            await self.bot.session.close()


def dp_allowed() -> list[str]:
    return ["message", "callback_query"]
