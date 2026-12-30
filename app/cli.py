"""Command-line administration & interactive account login."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from app.config import settings
from app.logging_setup import get_logger, redact, safe_error, setup_logging
from app.models import JobKind
from app.runtime import Runtime

log = get_logger("cli")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.cli", description="Telegram Member Manager CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    login = sub.add_parser("login", help="Add/authorize a user account interactively")
    login.add_argument("phone", help="Phone number with country code, e.g. +98912...")
    login.add_argument("--session-string", help="Optional Telethon StringSession to import")

    sub.add_parser("list-accounts", help="Show connected accounts")
    exp = sub.add_parser("export-session", help="Export StringSession for deployment")
    exp.add_argument("phone")

    src = sub.add_parser("add-source", help="Register & join a source group")
    src.add_argument("link")
    src.add_argument("--no-join", action="store_true")

    tgt = sub.add_parser("set-target", help="Set destination group")
    tgt.add_argument("link")

    col = sub.add_parser("collect", help="Collect active members")
    col.add_argument("--days", type=int, default=None)
    col.add_argument("--wait", action="store_true", help="Wait for completion")

    mig = sub.add_parser("migrate", help="Add collected members to target")
    mig.add_argument("--limit", type=int, default=None)
    mig.add_argument("--wait", action="store_true")

    run = sub.add_parser("run", help="Full pipeline: join -> collect -> migrate")
    run.add_argument("--limit", type=int, default=None)
    run.add_argument("--wait", action="store_true")

    from app.i18n import LANG_CODES

    setup = sub.add_parser("setup", help="Guided first-run setup wizard")
    setup.add_argument("--lang", choices=sorted(LANG_CODES), default=None, help="Wizard language code")

    mode = sub.add_parser("mode", help="Show or switch LIVE / DRY-RUN")
    mode.add_argument("state", nargs="?", choices=["on", "off", "status"], default="status")

    sub.add_parser("status", help="Show current state")
    sub.add_parser("check", help="Validate config & connectivity")
    sub.add_parser("pause", help="Pause a running job at the next safe point")
    sub.add_parser("resume", help="Resume a paused job")
    sub.add_parser("stop", help="Stop a running job at the next safe point")
    backup = sub.add_parser("backup", help="Create a WAL-consistent database backup")
    backup.add_argument("path", nargs="?", help="Backup destination file")
    purge_one = sub.add_parser("purge-member", help="Permanently delete one member and related data")
    purge_one.add_argument("user_id", type=int)
    purge_one.add_argument("--yes", action="store_true", help="Confirm permanent deletion")
    purge_bulk = sub.add_parser("purge-members", help="Permanently delete members older than N days")
    purge_bulk.add_argument("--older-than", type=int, default=None, metavar="DAYS")
    purge_bulk.add_argument("--yes", action="store_true", help="Confirm permanent deletion")
    reset = sub.add_parser("reset-db", help="Delete all local state (requires --yes)")
    reset.add_argument("--yes", action="store_true")
    sub.add_parser("bot", help="Run control bot + workers")
    return p


async def _shutdown(rt: Runtime) -> None:
    """Stop an in-flight job cleanly and release client connections on exit/interrupt."""
    task = rt.orch.active_task
    if task is not None and not task.done():
        try:
            rt.orch.stop()
        except Exception as exc:
            log.warning("stop request during shutdown failed: %s", safe_error(exc))
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.warning("in-flight job shutdown failed: %s", safe_error(exc))
    try:
        await rt.stop()
    except Exception as exc:
        log.warning("runtime shutdown failed: %s", safe_error(exc))


async def run_async(args: argparse.Namespace) -> int:
    setup_logging()
    rt = Runtime()
    try:
        return await _run_command(args, rt)
    finally:
        await _shutdown(rt)


async def _run_command(args: argparse.Namespace, rt: Runtime) -> int:
    if args.cmd == "reset-db":
        if not getattr(args, "yes", False):
            print("Use: python -m app.cli reset-db --yes")
            return 1
        if rt.db.path.resolve() != settings.db_file.resolve():
            print("[ERROR] Refusing to delete unexpected database path")
            return 1
        rt.db.path.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            rt.db.path.with_name(rt.db.path.name + suffix).unlink(missing_ok=True)
        print("Database removed.")
        return 0

    if args.cmd == "backup":
        from pathlib import Path

        dest = Path(args.path) if args.path else settings.db_file.with_suffix(".backup.db")
        try:
            out = rt.db.backup(dest)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"[ERROR] backup failed: {redact(str(exc))[:160]}")
            return 1
        print(f"Backup created: {out}")
        return 0

    if args.cmd == "purge-member":
        if args.user_id <= 0:
            print("[ERROR] user_id must be a positive integer")
            return 1
        result = rt.db.purge_member(args.user_id, dry_run=not args.yes)
        if not any(result.values()):
            print(f"No stored data for user_id={args.user_id}")
            return 0
        summary = (
            f"members={result['members']} events={result['events']} "
            f"job_items={result['job_items']}"
        )
        if not args.yes:
            print(
                f"Would permanently delete user_id={args.user_id}: {summary}; "
                "re-run with --yes to confirm"
            )
            return 0
        print(f"Purged user_id={args.user_id}: {summary}")
        return 0

    if args.cmd == "purge-members":
        days = args.older_than if args.older_than is not None else settings.member_retention_days
        if days <= 0:
            print("[ERROR] provide --older-than DAYS (or set MEMBER_RETENTION_DAYS > 0)")
            return 1
        result = rt.db.purge_expired_members(days, dry_run=not args.yes)
        summary = (
            f"members={result['members']} events={result['events']} "
            f"job_items={result['job_items']}"
        )
        if not args.yes:
            print(
                f"Would permanently delete members older than {days} days: {summary}; "
                "re-run with --yes to confirm"
            )
            return 0
        print(f"Purged members older than {days} days: {summary}")
        return 0

    if args.cmd == "bot":
        from app.bot import ControlBot
        await rt.start(require_bot=True)
        control = ControlBot(rt.db, rt.pool, rt.orch)
        try:
            await control.run()
        finally:
            await rt.stop()
        return 0

    if args.cmd == "setup":
        from app.setup_wizard import run_setup

        from app.i18n import normalize_lang

        lang = args.lang or normalize_lang(os.environ.get("LANG", ""), default="en")
        return await run_setup(lang=lang)

    if args.cmd == "mode":
        from app.safety import set_live_mode

        if args.state == "on":
            set_live_mode(True)
        elif args.state == "off":
            set_live_mode(False)
        print("mode:", "LIVE" if settings.enable_real_actions else "DRY-RUN")
        return 0

    if args.cmd not in (
        "reset-db", "backup", "purge-member", "purge-members", "bot", "mode", "pause", "resume", "stop"
    ) and (
        args.cmd != "check" or settings.api_credentials_ok
    ):
        try:
            await rt.start(require_bot=False)
        except RuntimeError as exc:
            print(f"[ERROR] {safe_error(exc)}")
            return 1

    if args.cmd == "login":
        try:
            acc = await rt.pool.login(args.phone, args.session_string)
            me = await rt.pool.client(acc.id).get_me()
            print(f"✅ Logged in: account=#{acc.id} {me.phone or acc.phone} ({me.first_name})")
            return 0
        except Exception as exc:
            print(f"[ERROR] login failed: {safe_error(exc)}")
            return 1

    if args.cmd == "list-accounts":
        for a in rt.db.list_accounts():
            online = "online" if rt.pool.client(a.id) else "offline"
            print(f"#{a.id} {a.phone} | {a.status} | {online} | hour={a.adds_last_hour} day={a.adds_today} | flood={a.flood_until}")
        return 0

    if args.cmd == "export-session":
        acc = rt.db.get_account_by_phone(args.phone)
        if not acc:
            print("Account not found")
            return 1
        val = await rt.pool.export_session_string(acc.id)
        if not val:
            print("Session not available (account not connected)")
            return 1
        print(val)
        return 0

    if args.cmd == "add-source":
        print(await rt.orch.add_source(args.link, join_now=not args.no_join))
        return 0

    if args.cmd == "set-target":
        print(await rt.orch.set_target(args.link))
        return 0

    if args.cmd in ("collect", "migrate", "run"):
        kind = {"collect": JobKind.COLLECT, "migrate": JobKind.MIGRATE, "run": JobKind.FULL}[args.cmd]
        job_id = rt.orch.start(
            kind,
            limit=getattr(args, "limit", None),
            lookback_days=getattr(args, "days", None),
        )
        print(f"Started job=#{job_id} ({kind.value})")
        if getattr(args, "wait", False):
            while rt.orch.is_running:
                await asyncio.sleep(1)
            job = rt.db.get_job(job_id) or {}
            status = job.get("status")
            print(f"Finished: {redact(job)}")
            return 0 if status == "completed" else 1
        return 0

    if args.cmd in ("pause", "resume", "stop"):
        if args.cmd == "pause":
            rt.orch.pause()
        elif args.cmd == "resume":
            rt.orch.resume()
        else:
            rt.orch.stop()
        print(f"{args.cmd} requested")
        return 0

    if args.cmd == "status":
        job = rt.db.latest_job()
        target = rt.db.get_target_chat()
        print("mode:", "LIVE" if settings.enable_real_actions else "DRY-RUN")
        print("accounts:", len(rt.db.list_accounts()), "online:",
              sum(1 for c in rt.pool.clients.values() if c.is_connected()))
        print("source chats:", len(rt.db.list_chats("source")), "target:", redact(target.title or target.entity_id) if target else "NOT SET")
        print("members:", rt.db.member_stats())
        print("last job:", redact(job))
        if job:
            print("item counts:", rt.db.job_counts(job["id"]))
        return 0

    if args.cmd == "check":
        print("API_ID/API_HASH:", "OK" if settings.api_credentials_ok else "MISSING OR PLACEHOLDER (https://my.telegram.org/apps -> Development Tools)")
        print("BOT_TOKEN:", "OK" if settings.bot_token_ok else "MISSING OR PLACEHOLDER")
        print("ADMIN_IDS:", settings.admin_ids or "MISSING")
        print("mode:", "LIVE" if settings.enable_real_actions else "DRY-RUN")
        print("accounts:", len(rt.db.list_accounts()), "online:",
              sum(1 for c in rt.pool.clients.values() if c.is_connected()))
        target = rt.db.get_target_chat()
        print("target:", target.title if target else "NOT SET")
        if target:
            for a in rt.db.list_accounts():
                client = rt.pool.client(a.id)
                if not client:
                    continue
                try:
                    entity = await client.get_entity(target.entity_id)
                except ValueError:
                    await client.get_dialogs(limit=None)
                    entity = await client.get_entity(target.entity_id)
                print(f"  admin check account={a.id}:", await rt.pool.check_admin(a.id, entity))
        return 0

    return 0


def main() -> None:
    # Windows consoles often default to cp1252, which cannot print Persian/emoji output.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    if len(sys.argv) == 2 and sys.argv[1] == "reset-db":
        parser.error("reset-db requires --yes")
    args = parser.parse_args()
    try:
        code = asyncio.run(run_async(args))
    except KeyboardInterrupt:
        print("\nInterrupted.")
        code = 130
    except Exception as exc:
        log.exception("fatal error")
        print(f"[ERROR] {safe_error(exc)}")
        code = 1
    raise SystemExit(code)


if __name__ == "__main__":
    main()
