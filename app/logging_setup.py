"""Console + rotating file logging, with secret/phone redaction."""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler

from app.config import settings
from app.permissions import restrict_private_dir, restrict_private_file

# Patterns for data that must never appear in logs or user-facing chat messages.
_PHONE_RE = re.compile(r"(?<!\d)\+?\d[\d\s\-().]{7,}\d(?!\d)")
_API_HASH_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")
_BOT_TOKEN_RE = re.compile(r"\b\d{5,12}:[A-Za-z0-9_-]{20,}\b")
_INVITE_RE = re.compile(
    r"(t\.me/\+|t\.me/joinchat/|t\.me/c/\d+/)[A-Za-z0-9_-]{8,}", re.IGNORECASE
)
_INVITE_FIELD_RE = re.compile(
    r"(?i)(invite[_-]?hash[\"']?\s*[:=]\s*[\"']?)[A-Za-z0-9_-]{8,}"
)


def redact(text: str) -> str:
    """Mask phone numbers, API hashes, bot tokens and every invite-link form."""
    out = _BOT_TOKEN_RE.sub("<bot_token>", str(text))
    out = _INVITE_RE.sub(r"\1<invite>", out)
    out = _INVITE_FIELD_RE.sub(r"\1<invite>", out)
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
                # Keep a redacted traceback instead of dropping diagnostics entirely.
                formatted = record.exc_text or logging.Formatter().formatException(record.exc_info)
                record.exc_text = redact(formatted)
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
    restrict_private_dir(settings.log_path)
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

    # Filters on a parent logger do NOT run for records emitted by child loggers
    # (app.accounts, app.bot, ...). Attach to every handler so all output is redacted.
    redacting = RedactingFilter()
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    console.addFilter(redacting)
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    file_handler.addFilter(redacting)
    root.addHandler(file_handler)
    restrict_private_file(log_file)

    # Silence noisy Telethon / aiohttp internals
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    return root


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"app.{name}")
