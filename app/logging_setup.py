"""Console + rotating file logging, with secret/phone redaction."""

from __future__ import annotations

import logging
import os
import re
import sys
from logging.handlers import RotatingFileHandler

from app.config import settings

# Patterns for data that must never appear in logs or user-facing chat messages.
_PHONE_RE = re.compile(r"(?<!\d)\+?\d[\d\s\-().]{7,}\d(?!\d)")
_API_HASH_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")
_BOT_TOKEN_RE = re.compile(r"\b\d{5,12}:[A-Za-z0-9_-]{20,}\b")
_INVITE_RE = re.compile(r"(t\.me/\+)[A-Za-z0-9_-]{8,}", re.IGNORECASE)


def redact(text: str) -> str:
    """Mask phone numbers, API hashes, bot tokens and invite links in text."""
    out = _BOT_TOKEN_RE.sub("<bot_token>", str(text))
    out = _INVITE_RE.sub(r"\1<invite>", out)
    out = _API_HASH_RE.sub("<api_hash>", out)
    out = _PHONE_RE.sub("<phone>", out)
    return out


class RedactingFilter(logging.Filter):
    """Apply redaction to every log record before it reaches any handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = redact(msg)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
            if record.exc_info:
                record.exc_text = redact(record.exc_text or "")
                record.exc_info = None
        except Exception:
            record.msg = "<log redaction error>"
            record.args = ()
        return True


def safe_error(exc: Exception) -> str:
    """Return a short, privacy-safe reason for display in chat or terminal."""
    from app.account_manager import classify_error

    try:
        code = classify_error(exc)
    except Exception:
        code = type(exc).__name__
    return redact(code)[:160]


def setup_logging() -> logging.Logger:
    settings.log_path.mkdir(parents=True, exist_ok=True)
    log_file = settings.log_path / "app.log"

    root = logging.getLogger("app")
    root.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    root.handlers.clear()
    root.propagate = False
    root.addFilter(RedactingFilter())

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)-24s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    try:
        os.chmod(log_file, 0o600)
    except OSError:
        pass  # Windows relies on NTFS ACLs instead of POSIX mode bits

    # Silence noisy Telethon / aiohttp internals
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    return root


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"app.{name}")
