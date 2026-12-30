"""Cross-process advisory lock so two processes never share one Telethon session.

Telethon's SQLite session backend raises ``database is locked`` when the control
bot and a CLI command (or two CLI commands) use the same session file at once.
This lock fails fast with a clear error instead. Windows uses a named kernel
mutex released automatically on process exit; POSIX uses ``flock`` on a
sidecar ``.session.lock`` file. No phone number or session content is written
into the lock name.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any


class SessionInUseError(RuntimeError):
    """Raised when another process is already using the same session file."""


_LOCKED_MESSAGE = (
    "Session is already in use by another process (control bot or CLI). "
    "Stop that process first or use a different account."
)


class SessionLock:
    """Non-blocking per-session lock keyed by the canonical session path."""

    def __init__(self, session_path: str | Path) -> None:
        self._session_path = str(session_path)
        self._handle: Any = None
        self._fd: Any = None

    def _mutex_name(self) -> str:
        canonical = os.path.normcase(os.path.abspath(self._session_path))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:40]
        return f"Local\\MemberManagerSession-{digest}"

    def acquire(self) -> None:
        if self._handle is not None or self._fd is not None:
            return
        if sys.platform == "win32":
            self._acquire_windows()
        else:
            self._acquire_posix()

    def _acquire_windows(self) -> None:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateMutexW
        create.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        create.restype = wintypes.HANDLE
        handle = create(None, False, self._mutex_name())
        err = ctypes.get_last_error()
        if not handle:
            raise OSError(err, "could not create session lock")
        if err == 183:  # ERROR_ALREADY_EXISTS: held by this or another process
            self._close_windows_handle(kernel32, handle)
            raise SessionInUseError(_LOCKED_MESSAGE)
        self._handle = handle

    @staticmethod
    def _close_windows_handle(kernel32: Any, handle: Any) -> None:
        from ctypes import wintypes

        close = kernel32.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        close(handle)

    def _acquire_posix(self) -> None:
        import fcntl

        lock_path = Path(self._session_path + ".session.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_path, "a+b")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise SessionInUseError(_LOCKED_MESSAGE) from None
        try:
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n".encode("ascii"))
            fh.flush()
        except OSError:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()
            raise
        self._fd = fh

    def release(self) -> None:
        if self._handle is not None:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle, self._handle = self._handle, None
            self._close_windows_handle(kernel32, handle)
        if self._fd is not None:
            import fcntl

            fh, self._fd = self._fd, None
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                fh.close()
            except OSError:
                pass
