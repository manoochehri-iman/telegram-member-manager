"""Entrypoint for the single-file standalone Member Manager executable.

Double-clicking the built executable runs the guided setup wizard when needed
and then starts the Telegram control bot. Local state (.env, sessions, data,
logs) is stored next to the executable. Command-line arguments are forwarded to
the normal CLI (``MemberManager.exe --help``).
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any


def _configure_streams() -> None:
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def choose_language(stdin: Any = None, stdout: Any = None) -> str:
    """Prompt once for the wizard language; accepts a number (1-29) or a code."""
    from app.i18n import LANGUAGES, normalize_lang

    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stdout.write("Member Manager - Select setup language\n")
    stdout.write(", ".join(f"{i}:{code}" for i, (code, _name) in enumerate(LANGUAGES, 1)) + "\n")
    stdout.write("Language [code or number, Enter=English]: ")
    stdout.flush()
    raw = (stdin.readline() or "").strip()
    if not raw:
        return "en"
    if raw.isdigit():
        index = int(raw)
        if 1 <= index <= len(LANGUAGES):
            return LANGUAGES[index - 1][0]
        return "en"
    return normalize_lang(raw, default="en")


def setup_needed(configured: bool, has_accounts: bool) -> bool:
    """The wizard runs on first use or whenever no local account exists yet."""
    return (not configured) or (not has_accounts)


def _is_configured() -> bool:
    from app.config import settings

    return bool(settings.api_credentials_ok and settings.bot_token_ok and settings.admin_ids)


async def _run_desktop() -> int:
    from app.config import settings
    from app.runtime import Runtime
    from app.setup_wizard import run_setup

    rt = Runtime()
    try:
        if setup_needed(_is_configured(), bool(rt.db.list_accounts())):
            lang = choose_language()
            code = await run_setup(lang=lang, rt=rt)
            if code != 0:
                return code

        from app.bot import ControlBot

        connected = await rt.start(require_bot=True)
        if connected == 0:
            print(
                "[!] No authorized user accounts found.\n"
                "    Add one locally: MemberManager.exe login +989XXXXXXXXX"
            )
        control = ControlBot(rt.db, rt.pool, rt.orch)
        await control.run()
        return 0
    finally:
        await rt.stop()


def show_licenses() -> int:
    """Print the bundled third-party license notices (``--licenses``)."""
    from pathlib import Path

    bundle = getattr(sys, "_MEIPASS", None)
    candidates = []
    if bundle:
        candidates.append(Path(bundle) / "THIRD_PARTY_NOTICES.txt")
    candidates.append(Path(__file__).resolve().parent.parent / "THIRD_PARTY_NOTICES.txt")
    for path in candidates:
        if path.is_file():
            print(path.read_text(encoding="utf-8"))
            return 0
    print("THIRD_PARTY_NOTICES.txt not found in this build")
    return 1


def selftest() -> int:
    """Verify that all bundled modules, dependencies and locales load."""
    import importlib

    from app.config import ROOT, settings
    from app.i18n import LANGUAGES, load_catalog

    modules = (
        "app.account_manager",
        "app.bot",
        "app.cli",
        "app.collector",
        "app.config",
        "app.control",
        "app.db",
        "app.i18n",
        "app.joiner",
        "app.logging_setup",
        "app.migrator",
        "app.models",
        "app.orchestrator",
        "app.permissions",
        "app.rate_limiter",
        "app.runtime",
        "app.safety",
        "app.session_lock",
        "app.setup_wizard",
    )
    for name in modules:
        importlib.import_module(name)
    for dependency in ("aiohttp", "aiogram", "pydantic", "pydantic_settings", "telethon"):
        importlib.import_module(dependency)
    for code, _name in LANGUAGES:
        load_catalog(code)
    mode = "LIVE" if settings.enable_real_actions else "DRY-RUN"
    print(f"selftest OK: {len(LANGUAGES)} languages, root={ROOT}, mode={mode}")
    return 0


def _pause_on_error() -> None:
    try:
        input("Press Enter to close...")
    except (EOFError, KeyboardInterrupt):
        pass


def main(argv: list[str] | None = None) -> int:
    _configure_streams()
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--selftest":
        return selftest()
    if args and args[0] == "--licenses":
        return show_licenses()
    if args:
        from app.cli import main as cli_main

        sys.argv = [sys.argv[0], *args]
        try:
            cli_main()
        except SystemExit as exc:
            return int(exc.code or 0)
        return 0

    try:
        code = asyncio.run(_run_desktop())
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        try:
            from app.logging_setup import safe_error

            message = safe_error(exc)
        except Exception:
            message = type(exc).__name__
        print(f"[ERROR] {message}")
        code = 1
    if code != 0:
        _pause_on_error()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
