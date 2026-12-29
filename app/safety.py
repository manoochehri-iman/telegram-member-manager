"""Runtime control of the LIVE / DRY-RUN safety switch."""

from __future__ import annotations

import os
import re
from pathlib import Path

from app.config import ROOT, settings
from app.logging_setup import get_logger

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
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = original.splitlines()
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

    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out) + "\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows relies on NTFS ACLs

    settings.enable_real_actions = enabled
    log.info("safety mode set to %s", "LIVE" if enabled else "DRY-RUN")
    return enabled


def is_live() -> bool:
    return bool(settings.enable_real_actions)
