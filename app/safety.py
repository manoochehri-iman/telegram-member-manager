"""Runtime control of the LIVE / DRY-RUN safety switch."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from app.config import ROOT, settings
from app.logging_setup import get_logger
from app.permissions import restrict_private_file

log = get_logger("safety")

_KEY = re.compile(r"^\s*ENABLE_REAL_ACTIONS\s*=", re.IGNORECASE)
_ENV_FILE = ROOT / ".env"


def set_live_mode(enabled: bool, *, env_path: Path | None = None) -> bool:
    """Enable or disable real actions for the current process and persist to .env.

    Updates ``settings.enable_real_actions`` in memory so running bot workers see
    the change immediately, and rewrites only the ENABLE_REAL_ACTIONS line on disk
    (all other credentials and comments are preserved byte-for-byte).
    """
    path = Path(env_path) if env_path is not None else _ENV_FILE
    value = "true" if enabled else "false"
    if path.exists():
        with path.open("r", encoding="utf-8", newline="") as fh:
            original = fh.read()
    else:
        original = ""
    newline = "\r\n" if "\r\n" in original else "\n"
    lines = original.splitlines()
    trailing_nl = original.endswith(("\n", "\r"))
    replaced = False
    out: list[str] = []
    for line in lines:
        if not replaced and _KEY.match(line):
            out.append(f"ENABLE_REAL_ACTIONS={value}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        if out and out[-1].strip():
            out.append("")
        out.append(f"ENABLE_REAL_ACTIONS={value}")
    if sum(1 for line in out if _KEY.match(line)) != 1:
        raise ValueError("Ambiguous ENABLE_REAL_ACTIONS configuration in .env")

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".env.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            content = newline.join(out) + (newline if trailing_nl or not original else "")
            fh.write(content)
        restrict_private_file(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    with path.open("r", encoding="utf-8", newline="") as fh:
        persisted = [line.strip() for line in fh if _KEY.match(line)]
    if persisted != [f"ENABLE_REAL_ACTIONS={value}"]:
        raise RuntimeError("Could not verify ENABLE_REAL_ACTIONS in .env")
    restrict_private_file(path)

    settings.enable_real_actions = enabled
    # Keep child processes spawned from this process consistent with .env.
    if path == _ENV_FILE:
        os.environ["ENABLE_REAL_ACTIONS"] = value
    log.info("safety mode set to %s", "LIVE" if enabled else "DRY-RUN")
    return enabled


def is_live() -> bool:
    return bool(settings.enable_real_actions)
