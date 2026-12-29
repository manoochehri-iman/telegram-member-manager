"""Telegram control panel (aiogram 3) — admin-only commands."""

from __future__ import annotations

import asyncio
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.account_manager import AccountPool
from app.config import settings
from app.db import Database
from app.logging_setup import get_logger
from app.models import JobKind
from app.orchestrator import Orchestrator

log = get_logger("bot")


class AdminMiddleware(BaseMiddleware):
    async def __call__(self, handler: Any, event: Any, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        if settings.admin_ids and (not user or user.id not in settings.admin_ids):
            if isinstance(event, types.Message):
                await event.answer("⛔ شما مجوز استفاده از این ربات را ندارید.")
            elif isinstance(event, types.CallbackQuery):
                await event.answer("⛔ شما مجوز استفاده از این ربات را ندارید.", show_alert=True)
            return None
        return await handler(event, data)


def mode_badge() -> str:
    return "🟢 LIVE" if settings.enable_real_actions else "🔒 DRY-RUN"


class ControlBot:
    def __init__(self, db: Database, pool: AccountPool, orch: Orchestrator) -> None:
        self.db = db
        self.pool = pool
        self.orch = orch
        self.bot = Bot(token=settings.bot_token)
        self.dp = Dispatcher()
        self.dp.message.middleware(AdminMiddleware())
        self.dp.callback_query.middleware(AdminMiddleware())
        self._register()

        async def notify(text: str) -> None:
            for admin_id in settings.admin_ids:
                try:
                    await self.bot.send_message(admin_id, text)
                except Exception as exc:
                    log.warning("notify admin=%s failed: %s", admin_id, exc)

        self.orch.notify = notify

    # ── Guided in-bot onboarding ─────────────────────────────────────
    def _setup_keyboard(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="📡 وضعیت", callback_data="setup:status"),
                InlineKeyboardButton(text="📥 منبع اضافه کن", callback_data="setup:source"),
            ],
            [
                InlineKeyboardButton(text="🎯 مقصد تنظیم کن", callback_data="setup:target"),
                InlineKeyboardButton(text="🔎 پیش‌نمایش جمع‌آوری", callback_data="setup:collect"),
            ],
            [
                InlineKeyboardButton(text="🟢 چطور LIVE شود؟", callback_data="setup:live"),
                InlineKeyboardButton(text="❌ پایان راهنما", callback_data="setup:cancel"),
            ],
        ])

    def _setup_status_text(self) -> str:
        accounts = self.db.list_accounts()
        online = sum(1 for a in accounts if self.pool.client(a.id))
        sources = self.db.list_chats("source")
        target = self.db.get_target_chat()
        stats = self.db.member_stats()
        return (
            f"🧭 راهنمای قدم‌به‌قدم | {mode_badge()}\n\n"
            f"۱) اکانت متصل: {online} از {len(accounts)}\n"
            + ("" if online else "   ← در ترمینال بزنید: python -m app.cli login <شماره>\n")
            + f"۲) منبع: {len(sources)} گروه\n"
            + f"۳) مقصد: {target.title if target else 'تنظیم نشده'}\n"
            + f"۴) اعضای فعال پیداشده: {stats['total']}\n\n"
            "یک گزینه را انتخاب کنید یا مرحلهٔ بعدی را دنبال نمایید 👇"
        )

    async def _setup_reply(
        self,
        event: types.Message | types.CallbackQuery,
        text: str,
        step: str | None = None,
    ) -> None:
        if step is not None:
            self.db.set_flag("setup_step", step)
        if isinstance(event, types.CallbackQuery):
            await event.answer()
            await event.message.answer(text, reply_markup=self._setup_keyboard())
        else:
            await event.answer(text, reply_markup=self._setup_keyboard())

    def _register(self) -> None:
        dp = self.dp

        @dp.message(Command("start", "help"))
        async def cmd_help(msg: types.Message) -> None:
            text = (
                f"🤖 پنل مدیریت اعضای تلگرام | {mode_badge()}\n\n"
                "دستورات:\n"
                "/setup — راهنمای قدم‌به‌قدم راه‌اندازی\n"
                "/accounts — فهرست اکانت‌ها و وضعیت flooded/quota\n"
                "/sources — گروه‌های منبع\n"
                "/target — گروه مقصد\n"
                "/addsource <لینک یا @یوزرنیم> — اضافه کردن منبع\n"
                "/settarget <لینک یا @یوزرنیم> — تنظیم گروه مقصد\n"
                "/collect [روز] — جمع‌آوری ممبرهای فعال\n"
                "/migrate [تعداد] — اضافه کردن ممبرها به مقصد\n"
                "/run [تعداد] — تمام مراحل به ترتیب\n"
                "/status — وضعیت جاری و پیشرفت job\n"
                "/pause | /resume | /stop — کنترل اجرا\n"
                "/report — آمار کلی\n\n"
                f"تنظیمات: lookback={settings.collect_lookback_days}د، "
                f"تاخیر اضافه={settings.add_delay_seconds}ث، "
                f"سقف/اکانت/ساعت={settings.max_adds_per_account_per_hour}"
            )
            await msg.answer(text)

        @dp.message(Command("status"))
        async def cmd_status(msg: types.Message) -> None:
            lines = [f"📡 وضعیت | {mode_badge()}"]
            lines.append(f"اجرای فعال: {'بله' if self.orch.is_running else 'خیر'}")
            lines.append(f"توقف موقت: {'بله' if self.db.pause_requested else 'خیر'}")
            job = self.db.latest_job()
            if job:
                counts = self.db.job_counts(job["id"])
                lines.append(
                    f"آخرین job=#{job['id']} ({job['kind']}) | {job['status']} | "
                    f"Done={counts.get('done',0)} Skip={counts.get('skipped',0)} "
                    f"Pending={counts.get('pending',0)} Fail={counts.get('failed',0)} / {counts['total']}"
                )
                if job.get("error"):
                    lines.append(f"خطا: {job['error']}")
            stats = self.db.member_stats()
            lines.append(
                f"ممبرها: {stats['total']} (ربات={stats['bots']}, مستثنا={stats['excluded']}, "
                f"رویداد={stats['events']})"
            )
            await msg.answer("\n".join(lines))

        @dp.message(Command("accounts"))
        async def cmd_accounts(msg: types.Message) -> None:
            accounts = self.db.list_accounts()
            if not accounts:
                await msg.answer("هیچ اکنتی ثبت نشده. از CLI استفاده کنید:\npython -m app.cli login <phone>")
                return
            lines = ["👤 اکانت‌ها:"]
            for a in accounts:
                connected = "آنلاین" if self.pool.client(a.id) else "آفلاین"
                lines.append(
                    f"#{a.id} {a.phone} | {a.status} ({connected}) | "
                    f"امروز={a.adds_today}/1ساعت={a.adds_last_hour} | flood_until={a.flood_until or '-'}"
                )
            await msg.answer("\n".join(lines))

        @dp.message(Command("sources"))
        async def cmd_sources(msg: types.Message) -> None:
            chats = self.db.list_chats("source")
            if not chats:
                await msg.answer("منبعی ثبت نشده است.")
                return
            lines = ["📥 گروه‌های منبع:"]
            for c in chats:
                lines.append(
                    f"#{c.id} {c.title or c.entity_id} | @{c.username or '-'} | "
                    f"آخرین اسکن={c.last_scanned_at or '-'} | cursor={c.scan_cursor_id}"
                )
            pending = self.db.list_pending_chats()
            if pending:
                lines.append("⏳ در انتظار عضویت:")
                for p in pending:
                    lines.append(f"  {p['link']} ({p['kind']})")
            await msg.answer("\n".join(lines))

        @dp.message(Command("target"))
        async def cmd_target(msg: types.Message) -> None:
            target = self.db.get_target_chat()
            if not target:
                await msg.answer("گروه مقصد تنظیم نشده است.")
                return
            await msg.answer(
                f"🎯 مقصد: {target.title or target.entity_id} | id={target.entity_id} | "
                f"@{target.username or '-'}"
            )

        @dp.message(Command("addsource"))
        async def cmd_add_source(msg: types.Message, command: CommandObject) -> None:
            if not command.args:
                await msg.answer("استفاده: /addsource @username یا https://t.me/+invite_hash")
                return
            await msg.answer("⏳ در حال پردازش منبع...")
            try:
                result = await self.orch.add_source(command.args.strip())
                await msg.answer(result)
            except Exception as exc:
                await msg.answer(f"❌ خطا: {exc}")

        @dp.message(Command("settarget"))
        async def cmd_set_target(msg: types.Message, command: CommandObject) -> None:
            if not command.args:
                await msg.answer("استفاده: /settarget @username یا https://t.me/+invite_hash")
                return
            await msg.answer("⏳ در حال تنظیم مقصد...")
            try:
                result = await self.orch.set_target(command.args.strip())
                await msg.answer(result)
            except Exception as exc:
                await msg.answer(f"❌ خطا: {exc}")

        @dp.message(Command("collect"))
        async def cmd_collect(msg: types.Message, command: CommandObject) -> None:
            days = None
            if command.args:
                try:
                    days = int(command.args.strip())
                except ValueError:
                    await msg.answer("تعداد روزها باید عدد باشد.")
                    return
            try:
                job_id = self.orch.start(JobKind.COLLECT, created_by=msg.from_user.id, lookback_days=days)
                await msg.answer(f"📊 جمع‌آوری شروع شد (job=#{job_id})")
            except RuntimeError as exc:
                await msg.answer(f"⚠️ {exc}")

        @dp.message(Command("migrate", "run"))
        async def cmd_migrate(msg: types.Message, command: CommandObject) -> None:
            limit = None
            if command.args:
                try:
                    limit = int(command.args.strip())
                except ValueError:
                    await msg.answer("تعداد باید عدد باشد.")
                    return
            kind = JobKind.MIGRATE if msg.text.startswith("/migrate") else JobKind.FULL
            try:
                job_id = self.orch.start(kind, created_by=msg.from_user.id, limit=limit)
                await msg.answer(f"🚀 عملیات {kind.value} شروع شد (job=#{job_id})")
            except RuntimeError as exc:
                await msg.answer(f"⚠️ {exc}")

        @dp.message(Command("pause"))
        async def cmd_pause(msg: types.Message) -> None:
            self.orch.pause()
            await msg.answer("⏸️ توقف موقت درخواست شد (پس از اتمام عملیات جاری اعمال می‌شود).")

        @dp.message(Command("resume"))
        async def cmd_resume(msg: types.Message) -> None:
            self.orch.resume()
            await msg.answer("▶️ ادامه داده شد.")

        @dp.message(Command("stop"))
        async def cmd_stop(msg: types.Message) -> None:
            self.orch.stop()
            await msg.answer("🛑 درخواست توقف ارسال شد.")

        @dp.message(Command("report"))
        async def cmd_report(msg: types.Message) -> None:
            stats = self.db.member_stats()
            jobs = self.db.list_jobs(10)
            lines = [f"📈 گزارش | {mode_badge()}", f"ممبرها: {stats}"]
            lines.append("آخرین jobها:")
            for j in jobs:
                lines.append(f"  #{j['id']} {j['kind']}: {j['status']} ({j['created_at']})")
            await msg.answer("\n".join(lines))

        @dp.message(Command("setup"))
        async def cmd_setup(msg: types.Message) -> None:
            await self._setup_reply(msg, self._setup_status_text(), step="idle")

        @dp.callback_query(F.data.startswith("setup:"))
        async def cb_setup(cq: types.CallbackQuery) -> None:
            action = (cq.data or "").split(":", 1)[-1]
            if action == "status":
                await self._setup_reply(cq, self._setup_status_text(), step="idle")
            elif action == "source":
                await self._setup_reply(
                    cq,
                    "📥 لینک دعوت، @یوزرنیم یا ID عددی گروه منبع را بفرستید\n"
                    "(برای رد شدن /skip بفرستید)",
                    step="source",
                )
            elif action == "target":
                await self._setup_reply(
                    cq,
                    "🎯 لینک، @یوزرنیم یا ID عددی گروه مقصدِ خودتان را بفرستید\n"
                    "(باید ادمین آن باشید؛ برای رد شدن /skip بفرستید)",
                    step="target",
                )
            elif action == "collect":
                if not self.db.list_chats("source"):
                    await self._setup_reply(cq, "⚠️ هنوز منبعی ثبت نشده. ابتدا «منبع اضافه کن» را بزنید.", step="idle")
                    return
                try:
                    results = await self.orch.collector.collect_all()
                    stats = self.db.member_stats()
                    events = sum(r.get("new_events", 0) for r in results)
                    text = (
                        f"🔎 پیش‌نمایش جمع‌آوری: {events} رویداد جدید | "
                        f"{stats['total']} عضو فعال ذخیره شد\n"
                        "هیچ کسی اضافه نشد 🛡️"
                    )
                except Exception as exc:
                    text = f"⚠️ جمع‌آوری ناموفق بود: {exc}"
                await self._setup_reply(cq, text, step="idle")
            elif action == "live":
                await self._setup_reply(
                    cq,
                    "🟢 برای فعال‌سازی واقعی:\n"
                    "۱) در فایل .env خط ENABLE_REAL_ACTIONS=false را به true تغییر دهید\n"
                    "۲) ربات را ریستارت کنید و /status را ببینید (باید 🟢 LIVE نشان دهد)\n"
                    "۳) سپس با /migrate 5 یک تست کوچک بگیرید\n\n"
                    "تا این کار را خودتان نکنید، ربات در حالت امن DRY-RUN می‌ماند.",
                    step="idle",
                )
            elif action == "cancel":
                await self._setup_reply(cq, "👋 راهنما بسته شد. هر وقت خواستید /setup بزنید.", step="")

        @dp.message(F.text)
        async def setup_text(msg: types.Message) -> None:
            # Runs only after all command handlers; consumes replies inside guided setup.
            step = self.db.get_flag("setup_step", "")
            if step not in ("source", "target"):
                return
            text = (msg.text or "").strip()
            if text in ("/skip", "/cancel", "❌ انصراف"):
                await self._setup_reply(msg, "⏭️ رد شد. می‌توانید مرحلهٔ بعدی را انتخاب کنید:", step="idle")
                return
            try:
                result = (
                    await self.orch.add_source(text)
                    if step == "source"
                    else await self.orch.set_target(text)
                )
                next_step = "target" if step == "source" else "idle"
                await self._setup_reply(msg, f"{result}\n\nمرحلهٔ بعدی را انتخاب کنید 👇", step=next_step)
            except Exception as exc:
                await self._setup_reply(msg, f"❌ خطا: {exc}", step=step)

    async def run(self) -> None:
        log.info("starting control bot")
        try:
            await self.dp.start_polling(self.bot, allowed_updates=dp_allowed())
        finally:
            await self.bot.session.close()


def dp_allowed() -> list[str]:
    return ["message", "callback_query"]
