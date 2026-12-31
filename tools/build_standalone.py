"""Build the single-file, self-contained Member Manager executable.

Usage:  python tools/build_standalone.py

The result (``dist/standalone/MemberManager.exe`` on Windows) bundles Python,
all runtime dependencies, application modules and locale catalogs into one
file. Double-clicking it runs the guided wizard and then the control bot; local
state is stored next to the executable. No source files are extracted next to
the executable and no .env/session/database/log data is embedded.

Privacy: refuses to build if the application sources contain anything that
looks like a real secret or the author's repository/name.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from build_exe import KNOWN_PLACEHOLDERS, SECRET_PATTERNS  # noqa: E402

IDENTITY_PATTERNS = (
    re.compile(r"github\.com/manoochehri", re.IGNORECASE),
    re.compile(r"Iman\s+Manoochehri", re.IGNORECASE),
)

VERSION_INFO = """\
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(1, 0, 0, 0),
    prodvers=(1, 0, 0, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [StringStruct('CompanyName', 'Member Manager'),
         StringStruct('FileDescription', 'Member Manager'),
         StringStruct('FileVersion', '1.0.0'),
         StringStruct('InternalName', 'MemberManager'),
         StringStruct('LegalCopyright', ''),
         StringStruct('OriginalFilename', 'MemberManager.exe'),
         StringStruct('ProductName', 'Member Manager'),
         StringStruct('ProductVersion', '1.0.0')])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def standalone_files(root: Path) -> list[Path]:
    """Application sources and locale catalogs bundled into the executable."""
    base = root / "app"
    return sorted(
        p for p in base.rglob("*")
        if p.is_file() and p.suffix in {".py", ".json"}
    )


def audit_standalone(root: Path) -> list[Path]:
    """Return source files containing secrets or author identity strings."""
    hits: list[Path] = []
    patterns = (*SECRET_PATTERNS, *IDENTITY_PATTERNS)
    for path in standalone_files(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        for dummy in KNOWN_PLACEHOLDERS:
            text = text.replace(dummy, "")
        if any(pattern.search(text) for pattern in patterns):
            hits.append(path.relative_to(root))
    return hits


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller is required to build the executable: pip install pyinstaller==6.22.3")
        return 1

    bad = audit_standalone(ROOT)
    if bad:
        print("Refusing to build: potential secrets or author identity found in app sources:")
        for rel in bad:
            print("  -", rel.as_posix())
        return 1

    dist = ROOT / "dist" / "standalone"
    work = ROOT / "build" / "standalone"
    work.mkdir(parents=True, exist_ok=True)
    sep = ";" if sys.platform == "win32" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile", "--console", "--clean", "--noconfirm",
        "--name", "MemberManager",
        "--distpath", str(dist),
        "--workpath", str(work),
        "--specpath", str(work),
        "--paths", str(ROOT),
        "--add-data", f"{ROOT / 'app' / 'locales'}{sep}app/locales",
        "--add-data", f"{ROOT / 'THIRD_PARTY_NOTICES.txt'}{sep}.",
        "--exclude-module", "PyInstaller",
        "--exclude-module", "pytest",
        "--exclude-module", "tkinter",
    ]
    if sys.platform == "win32":
        version_file = work / "version_info.txt"
        version_file.write_text(VERSION_INFO, encoding="utf-8")
        cmd += ["--version-file", str(version_file)]
    cmd.append(str(ROOT / "tools" / "standalone_entry.py"))

    rc = subprocess.run(cmd, cwd=ROOT, check=False).returncode
    exe = dist / ("MemberManager.exe" if sys.platform == "win32" else "MemberManager")
    if rc == 0 and exe.is_file():
        print(f"Built: {exe} ({exe.stat().st_size / 1_048_576:.1f} MB)")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
