"""Standalone Windows .exe launcher/installer for Telegram Member Manager.

The executable embeds only public source files (never .env, sessions, database or
logs). On first launch it extracts the application next to the .exe and runs
install.bat, which bootstraps a private Python via SHA-256-verified uv and starts
the multilingual setup wizard. Subsequent launches start the bot directly.

Developer smoke test:  MemberManager.exe --check --target <temp-dir>
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

PAYLOAD_FILES = (
    "install.bat",
    "install.sh",
    "run.bat",
    "requirements.txt",
    ".env.example",
    "LICENSE",
    "README.md",
    "pyproject.toml",
    "config/settings.example.json",
)
PAYLOAD_DIRS = ("app", "docs")
EXCLUDED_PARTS = frozenset({".git", ".venv", ".tools", "dist", "build", "__pycache__", "sessions", "data", "logs"})
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".session", ".session-journal")
EXCLUDED_NAMES = frozenset({".env", "state.db", "app.log"})


def _source_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def _is_safe(relative: Path) -> bool:
    parts = relative.parts
    if any(p in EXCLUDED_PARTS for p in parts):
        return False
    if relative.name in EXCLUDED_NAMES or relative.name.endswith(EXCLUDED_SUFFIXES):
        return False
    return True


def iter_payload(root: Path) -> list[Path]:
    """Return public payload files relative to ``root``, sorted deterministically."""
    found: list[Path] = []
    for name in PAYLOAD_FILES:
        rel = Path(name)
        if _is_safe(rel) and (root / rel).is_file():
            found.append(rel)
    for d in PAYLOAD_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if _is_safe(rel):
                found.append(rel)
    return sorted(set(found))


def _same_content(src: Path, dst: Path) -> bool:
    if not dst.is_file() or src.stat().st_size != dst.stat().st_size:
        return False
    h1 = hashlib.sha256(src.read_bytes()).hexdigest()
    h2 = hashlib.sha256(dst.read_bytes()).hexdigest()
    return h1 == h2


def extract_payload(root: Path, target: Path) -> int:
    """Copy public payload into ``target`` without touching user data; return count copied."""
    copied = 0
    for rel in iter_payload(root):
        src = root / rel
        dst = target / rel
        if _same_content(src, dst):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    return copied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Telegram Member Manager launcher")
    parser.add_argument("--check", action="store_true", help="Only extract payload and verify, do not launch")
    parser.add_argument("--target", type=Path, default=None, help="Extraction directory (default: next to the .exe)")
    args = parser.parse_args(argv)

    root = _source_root()
    frozen = bool(getattr(sys, "frozen", False))
    target = args.target or (Path(sys.executable).parent / "MemberManager" if frozen else root)
    target = target.resolve()
    try:
        target.mkdir(parents=True, exist_ok=True)
        copied = extract_payload(root, target)
    except Exception as exc:
        print(f"[ERROR] Could not prepare application files: {type(exc).__name__}: {exc}")
        return 1

    print(f"Telegram Member Manager | files ready in: {target} ({copied} updated)")
    if args.check:
        return 0

    venv_python = target / ".venv" / "Scripts" / "python.exe"
    script = "run.bat" if venv_python.is_file() else "install.bat"
    try:
        import subprocess

        result = subprocess.run(["cmd", "/c", script], cwd=target, check=False)
        return int(result.returncode)
    except Exception as exc:
        print(f"[ERROR] Could not start {script}: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
