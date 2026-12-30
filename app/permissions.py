"""Restrict local secret and state files to the current OS user."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

_log = logging.getLogger("app.permissions")


@lru_cache(maxsize=1)
def _current_sid() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"],
            capture_output=True, text=True, errors="replace", check=False,
        )
    except OSError as exc:
        _log.debug("could not read current user SID: %s", exc)
        return None
    sid = res.stdout.strip()
    return sid if sid.startswith("S-1-") else None


def restrict_private_file(path: Path | str) -> None:
    """Best-effort owner-only ACL / mode for local secrets, sessions and state."""
    p = Path(path)
    if not p.exists():
        return
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass  # POSIX mode bits are ignored on Windows; ACL below applies there.
    if sys.platform != "win32":
        return
    sid = _current_sid()
    if not sid:
        return
    try:
        res = subprocess.run(
            ["icacls", str(p), "/inheritance:r", "/grant:r", f"*{sid}:(F)"],
            capture_output=True, text=True, errors="replace", check=False,
        )
        if res.returncode != 0:
            _log.debug("ACL restriction skipped for %s: %s", p.name, res.stderr.strip()[:120])
    except OSError as exc:
        _log.debug("ACL restriction skipped for %s: %s", p.name, exc)


def restrict_private_dir(path: Path | str) -> None:
    """Restrict a private directory and everything already in it to the current user."""
    p = Path(path)
    if not p.is_dir():
        return
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    if sys.platform != "win32":
        return
    sid = _current_sid()
    if not sid:
        return
    try:
        res = subprocess.run(
            ["icacls", str(p), "/inheritance:r", "/grant:r", f"*{sid}:(F)", "/T"],
            capture_output=True, text=True, errors="replace", check=False,
        )
        if res.returncode != 0:
            _log.debug("ACL restriction skipped for dir %s: %s", p.name, res.stderr.strip()[:120])
    except OSError as exc:
        _log.debug("ACL restriction skipped for dir %s: %s", p.name, exc)
