"""Generate ``THIRD_PARTY_NOTICES.txt`` from the locked runtime dependencies.

Usage:  python tools/generate_notices.py

Every package listed in ``requirements.lock`` is resolved from the installed
distribution metadata, and its license text(s) are copied verbatim from the
installed wheel. The PyInstaller bootloader notice is appended because the
compiled bootloader and runtime hooks are embedded in the standalone exe.
"""

from __future__ import annotations

import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
OUT = ROOT / "THIRD_PARTY_NOTICES.txt"

_PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)")


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def is_license_file(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return any(p.upper().startswith(("LICENSE", "COPYING", "NOTICE")) for p in parts[1:])


def main() -> int:
    pins: list[tuple[str, str]] = []
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        match = _PIN_RE.match(line)
        if match:
            pins.append((match.group(1), match.group(2)))
    if not pins:
        print("No pinned packages found in requirements.lock")
        return 1

    dists = {normalize(d.metadata["Name"] or ""): d for d in metadata.distributions()}
    sections: list[str] = [
        "Member Manager - Third-Party Notices",
        "=====================================",
        "",
        "This file lists the third-party packages distributed with Member Manager",
        "and reproduces their license texts. The application itself is licensed",
        "under the MIT License (see LICENSE).",
        "",
    ]

    # PyInstaller runtime hooks may bundle these support packages as well.
    extra = ["packaging", "setuptools"]
    seen = {normalize(name) for name, _version in pins}
    targets: list[tuple[str, str | None]] = [(name, version) for name, version in pins]
    targets += [(name, None) for name in extra if normalize(name) not in seen]

    missing: list[str] = []
    for name, version in sorted(targets, key=lambda item: item[0].lower()):
        dist = dists.get(normalize(name))
        if dist is None:
            if version is not None:
                missing.append(name)
            continue
        meta = dist.metadata
        license_expr = meta.get("License-Expression") or ""
        if not license_expr:
            license_expr = " ".join((meta.get("License") or "").split())
            if len(license_expr) > 120 or not license_expr:
                classifiers = [
                    c.split("::")[-1].strip()
                    for c in (meta.get_all("Classifier") or [])
                    if c.startswith("License ::")
                ]
                license_expr = "; ".join(classifiers) or "see license text below"
        home = meta.get("Home-page") or ""
        if not home:
            for url in meta.get_all("Project-URL") or []:
                if url.lower().startswith(("homepage", "repository", "source")):
                    home = url.split(",", 1)[-1].strip()
                    break
        sections += [
            "-" * 78,
            f"{meta.get('Name')} {dist.version}",
            f"License: {license_expr}",
            f"Source: {home or 'see package metadata'}",
            "-" * 78,
            "",
        ]
        files = sorted(
            (f for f in (dist.files or []) if is_license_file(str(f))),
            key=lambda f: (str(f).count("/"), str(f)),
        )
        found = False
        for rel in files:
            path = Path(dist.locate_file(rel))
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                sections += [f"--- {rel.as_posix()} ---", text, ""]
                found = True
        if not found:
            sections += ["(no license text file was installed for this package)", ""]

    if missing:
        print("Missing installed distributions: " + ", ".join(missing))
        return 1

    pyi = dists.get("pyinstaller")
    if pyi is not None:
        copying = next(
            (f for f in (pyi.files or []) if str(f).replace("\\", "/").endswith("/COPYING.txt")),
            None,
        )
        if copying is not None:
            text = Path(pyi.locate_file(copying)).read_text(encoding="utf-8", errors="replace").strip()
            sections += [
                "-" * 78,
                f"PyInstaller {pyi.version} (build tool)",
                "License: GPLv2-or-later with the Bootloader Exception (see below)",
                "The compiled bootloader and runtime hooks are embedded in the",
                "standalone executable; the Bootloader Exception permits distributing",
                "the resulting executable without imposing the GPL on the application.",
                "-" * 78,
                "",
                text,
                "",
            ]

    OUT.write_text("\n".join(sections), encoding="utf-8", newline="\n")
    print(f"Wrote {OUT.name}: {len(targets)} packages, {OUT.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
