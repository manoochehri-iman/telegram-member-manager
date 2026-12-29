"""Multilingual UI catalog (29 languages, Russian intentionally excluded).

English is the canonical key set; every language has a complete JSON catalog in
``app/locales/<code>.json``. Used by the installer, setup wizard and control bot.
Only codes listed in LANGUAGES are accepted (no user-supplied file paths).
"""

from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path

LANGUAGES: list[tuple[str, str]] = [
    ("en", "English"),
    ("fa", "Persian (فارسی)"),
    ("ar", "Arabic (العربية)"),
    ("tr", "Turkish (Türkçe)"),
    ("de", "German (Deutsch — Germany / Switzerland / Belgium)"),
    ("fr", "French (Français — France / Belgium / Switzerland)"),
    ("es", "Spanish (Español)"),
    ("it", "Italian (Italiano)"),
    ("pt", "Portuguese (Português)"),
    ("nl", "Dutch (Nederlands — Netherlands / Belgium)"),
    ("pl", "Polish (Polski)"),
    ("uk", "Ukrainian (Українська)"),
    ("hi", "Hindi (हिन्दी)"),
    ("ur", "Urdu (اردو)"),
    ("bn", "Bengali (বাংলা)"),
    ("id", "Indonesian (Bahasa Indonesia)"),
    ("ms", "Malay (Bahasa Melayu)"),
    ("th", "Thai (ไทย)"),
    ("vi", "Vietnamese (Tiếng Việt)"),
    ("zh", "Chinese (简体中文)"),
    ("ja", "Japanese (日本語)"),
    ("ko", "Korean (한국어)"),
    ("sw", "Swahili (Kiswahili)"),
    ("he", "Hebrew (עברית — Israel)"),
    ("el", "Greek (Ελληνικά)"),
    ("hy", "Armenian (Հայերեն)"),
    ("fi", "Finnish (Suomi)"),
    ("da", "Danish (Dansk)"),
    ("no", "Norwegian (Norsk)"),
]

LANG_CODES: frozenset[str] = frozenset(code for code, _ in LANGUAGES)
DEFAULT_LANG = "en"
BOT_DEFAULT_LANG = "fa"
LOCALES_DIR = Path(__file__).resolve().parent / "locales"


def normalize_lang(value: str | None, default: str = DEFAULT_LANG) -> str:
    """Return a supported language code, falling back to ``default``."""
    code = (value or "").strip().lower().split("-", 1)[0].split("_", 1)[0]
    return code if code in LANG_CODES else default


@lru_cache(maxsize=None)
def load_catalog(lang: str) -> dict[str, str]:
    """Load a locale JSON file by validated code."""
    code = normalize_lang(lang)
    path = LOCALES_DIR / f"{code}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid locale catalog: {code}")
    return data


def t(_lang: str, key: str, **kwargs: object) -> str:
    """Translate ``key`` into ``_lang`` and substitute ``{placeholders}``."""
    text = load_catalog(_lang).get(key)
    if text is None:
        text = load_catalog(DEFAULT_LANG).get(key, key)
    if not kwargs:
        return text
    try:
        return text.format(**kwargs)
    except (KeyError, ValueError):
        return text


def lang_list_text() -> str:
    return "\n".join(f"{i}) {code} — {name}" for i, (code, name) in enumerate(LANGUAGES, 1))


def resolve_choice(choice: str) -> str | None:
    """Accept a 1-based menu number or a language code."""
    val = (choice or "").strip()
    if val.isdigit():
        idx = int(val) - 1
        return LANGUAGES[idx][0] if 0 <= idx < len(LANGUAGES) else None
    code = normalize_lang(val, default="")
    return code or None


def _cli(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not argv or argv[0] == "list":
        print(lang_list_text())
        return 0
    cmd = argv[0]
    if cmd == "resolve" and len(argv) >= 2:
        code = resolve_choice(argv[1])
        if code:
            print(code)
            return 0
        return 1
    if cmd == "get" and len(argv) >= 3:
        print(t(argv[1], argv[2]))
        return 0
    if cmd == "check":
        en_keys = set(load_catalog("en"))
        for code, _ in LANGUAGES:
            assert set(load_catalog(code)) == en_keys, f"Incomplete catalog: {code}"
        print(f"OK: {len(LANGUAGES)} languages, {len(en_keys)} keys each")
        return 0
    print("Usage: python -m app.i18n [list | resolve <choice> | get <lang> <key> | check]")
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
