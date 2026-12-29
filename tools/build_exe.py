"""Build the standalone Windows MemberManager.exe (installer + launcher).

Usage:  python tools/build_exe.py

Privacy: scans the exact payload before compiling and refuses to embed secrets,
phone numbers, .env files or Telegram sessions. The resulting binary is written
to dist/MemberManager.exe and is intentionally not committed to git.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from exe_launcher import iter_payload  # noqa: E402

SECRET_PATTERNS = (
    re.compile(r"\b\d{5,12}:[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])"),
    re.compile(r"(?<!\d)\+?989\d{9}(?!\d)"),
    re.compile(r"t\.me/\+[A-Za-z0-9_-]{8,}", re.IGNORECASE),
)

# Documented dummy values shipped in .env.example and locale help examples.
KNOWN_PLACEHOLDERS = (
    "123456789:AAFxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "0123456789abcdef0123456789abcdef",
    "t.me/+invite_hash",
    "t.me/+AAAAAAAAAAAAAAAAAAAAAA",
)


def audit_payload(root: Path) -> list[Path]:
    """Return payload files containing anything that looks like a real secret."""
    hits: list[Path] = []
    for rel in iter_payload(root):
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        for dummy in KNOWN_PLACEHOLDERS:
            text = text.replace(dummy, "")
        if any(p.search(text) for p in SECRET_PATTERNS):
            hits.append(rel)
    return hits


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller is required to build the .exe: pip install pyinstaller==6.22.3")
        return 1

    bad = audit_payload(ROOT)
    if bad:
        print("Refusing to build: potential secrets found in payload:")
        for rel in bad:
            print("  -", rel.as_posix())
        return 1

    sep = ";" if sys.platform == "win32" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile", "--console", "--clean", "--noconfirm",
        "--name", "MemberManager",
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build"),
        "--specpath", str(ROOT / "build"),
    ]
    for rel in iter_payload(ROOT):
        cmd += ["--add-data", f"{ROOT / rel}{sep}{rel.parent.as_posix()}"]
    cmd.append(str(ROOT / "tools" / "exe_launcher.py"))

    rc = subprocess.run(cmd, cwd=ROOT, check=False).returncode
    exe = ROOT / "dist" / ("MemberManager.exe" if sys.platform == "win32" else "MemberManager")
    if rc == 0 and exe.is_file():
        print(f"Built: {exe} ({exe.stat().st_size / 1_048_576:.1f} MB)")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
