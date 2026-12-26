"""Entrypoint: python -m app  (runs the Telegram control bot)."""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.bot import ControlBot
from app.runtime import Runtime


async def main() -> None:
    rt = Runtime()
    connected = await rt.start()
    if connected == 0:
        print(
            "[!] No authorized user accounts found.\n"
            "    Add one first: python -m app.cli login +989XXXXXXXXX"
        )
    control = ControlBot(rt.db, rt.pool, rt.orch)
    try:
        await control.run()
    finally:
        await rt.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
