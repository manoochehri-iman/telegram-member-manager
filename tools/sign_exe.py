"""Authenticode-sign dist/MemberManager.exe on Windows.

Trusted distribution signing requires an OV/EV code-signing certificate (.pfx)
from a Certificate Authority. Pass its path with --pfx and set the password in
MM_SIGNING_PASSWORD (never on the command line or in chat). For local testing,
--self-signed creates a throwaway certificate in Cert:\\CurrentUser\\My and signs
with it; Windows will still show an untrusted publisher warning for that mode.

signtool.exe is obtained from Microsoft's official NuGet package
Microsoft.Windows.SDK.BuildTools (pinned, SHA-256 verified).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NUGET_VERSION = "10.0.26100.7175"
NUPKG_SHA256 = "318a11f1c636b5902566f2a1dd2b5609c0626eab230cc17b588fd0cd07c58ce6"
NUPKG_URL = (
    "https://api.nuget.org/v3-flatcontainer/microsoft.windows.sdk.buildtools/"
    f"{NUGET_VERSION}/microsoft.windows.sdk.buildtools.{NUGET_VERSION}.nupkg"
)
SIGNTOOL_ENTRY = "bin/10.0.26100.0/x64/signtool.exe"
LOCAL_SIGNTOOL = ROOT / ".tools" / "signtool" / "signtool.exe"
TIMESTAMP_URL = "http://timestamp.digicert.com"
SELF_SIGNED_SUBJECT = "CN=Member Manager Local Development (self-signed)"


def find_signtool() -> Path | None:
    if LOCAL_SIGNTOOL.is_file():
        return LOCAL_SIGNTOOL
    kits = Path(r"C:\Program Files (x86)\Windows Kits\10\bin")
    if kits.is_dir():
        matches = sorted(kits.glob("*/x64/signtool.exe"), reverse=True)
        if matches:
            return matches[0]
    found = shutil.which("signtool")
    return Path(found) if found else None


def bootstrap_signtool() -> Path:
    """Download the pinned official Microsoft SDK BuildTools package and extract signtool.exe."""
    with tempfile.TemporaryDirectory() as td:
        nupkg = Path(td) / "sdk.nupkg"
        urllib.request.urlretrieve(NUPKG_URL, nupkg)
        digest = hashlib.sha256(nupkg.read_bytes()).hexdigest()
        if digest != NUPKG_SHA256:
            raise RuntimeError("SHA-256 mismatch for Microsoft.Windows.SDK.BuildTools package")
        LOCAL_SIGNTOOL.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(nupkg) as zf:
            with zf.open(SIGNTOOL_ENTRY) as src, LOCAL_SIGNTOOL.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    return LOCAL_SIGNTOOL


def _run(cmd: list[str], *, secret: str | None = None) -> tuple[int, str]:
    res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", check=False)
    output = (res.stdout + res.stderr).strip()
    if secret:
        output = output.replace(secret, "<redacted>")
    return res.returncode, output


def create_self_signed_cert() -> str:
    """Create a local CodeSigning certificate in the user store; return its SHA-1 thumbprint."""
    ps = (
        "$ErrorActionPreference='Stop'; "
        f"$c = New-SelfSignedCertificate -Type CodeSigningCert -Subject '{SELF_SIGNED_SUBJECT}' "
        "-CertStoreLocation 'Cert:\\CurrentUser\\My' -KeyUsage DigitalSignature "
        "-HashAlgorithm SHA256 -KeyExportPolicy NonExportable; "
        "$c.Thumbprint"
    )
    rc, out = _run(["powershell", "-NoProfile", "-Command", ps])
    if rc != 0:
        raise RuntimeError(f"Could not create local self-signed certificate: {out[:300]}")
    thumbprint = out.strip().splitlines()[-1].strip().upper()
    if not re.fullmatch(r"[0-9A-F]{40}", thumbprint):
        raise RuntimeError("Unexpected certificate thumbprint")
    return thumbprint


def import_pfx(pfx: Path) -> str:
    """Import a PFX into the current user's store without exposing the password in argv."""
    escaped = str(pfx).replace("'", "''")
    ps = (
        "$ErrorActionPreference='Stop'; "
        "$pw = ConvertTo-SecureString -String $env:MM_SIGNING_PASSWORD -AsPlainText -Force; "
        f"$c = Import-PfxCertificate -FilePath '{escaped}' -CertStoreLocation 'Cert:\\CurrentUser\\My' "
        "-Password $pw -Exportable; "
        "$c.Thumbprint"
    )
    rc, out = _run(["powershell", "-NoProfile", "-Command", ps])
    if rc != 0:
        raise RuntimeError(f"Could not import PFX certificate: {out[:300]}")
    thumbprint = out.strip().splitlines()[-1].strip().upper()
    if not re.fullmatch(r"[0-9A-F]{40}", thumbprint):
        raise RuntimeError("Unexpected certificate thumbprint")
    return thumbprint


def sign(
    exe: Path,
    signtool: Path,
    *,
    pfx: Path | None = None,
    thumbprint: str | None = None,
    timestamp_url: str = TIMESTAMP_URL,
) -> int:
    if not exe.is_file():
        raise FileNotFoundError(exe)
    cmd = [str(signtool), "sign", "/fd", "sha256", "/tr", timestamp_url, "/td", "sha256"]
    if pfx is not None:
        if not os.environ.get("MM_SIGNING_PASSWORD"):
            raise RuntimeError("Set MM_SIGNING_PASSWORD in the environment to use --pfx")
        thumbprint = import_pfx(pfx)
        cmd += ["/s", "MY", "/sha1", thumbprint]
    elif thumbprint is not None:
        cmd += ["/s", "MY", "/sha1", thumbprint]
    else:
        raise RuntimeError("Provide --pfx or --self-signed to sign")
    secret: str | None = None
    cmd.append(str(exe))
    rc, out = _run(cmd, secret=secret)
    if out:
        print(out)
    if rc != 0:
        print("[ERROR] Signing failed. Check the certificate, password, and timestamp server connection.")
    return rc


def verify(exe: Path, signtool: Path, *, self_signed: bool = False) -> int:
    if self_signed:
        # signtool /pa requires a trusted root; a local self-signed cert is untrusted by design.
        ps = (
            "$s = Get-AuthenticodeSignature -LiteralPath '%s'; "
            "[pscustomobject]@{ Status = [string]$s.Status; "
            "Signer = [string]$s.SignerCertificate.Subject; "
            "Timestamp = [string]$s.TimeStamperCertificate.Subject } | ConvertTo-Json -Compress"
        ) % str(exe)
        rc, out = _run(["powershell", "-NoProfile", "-Command", ps])
        print(out)
        try:
            import json

            info = json.loads(out.splitlines()[-1])
        except (ValueError, IndexError):
            info = {}
        if rc != 0 or not info.get("Signer") or not info.get("Timestamp"):
            print("[ERROR] Signature or RFC3161 timestamp missing.")
            return 1
        print("Self-signed Authenticode signature + timestamp present; publisher is untrusted (local testing only).")
        return 0
    rc, out = _run([str(signtool), "verify", "/pa", "/v", str(exe)])
    print(out)
    return rc


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Authenticode-sign MemberManager.exe")
    p.add_argument("--exe", type=Path, default=ROOT / "dist" / "MemberManager.exe")
    p.add_argument("--pfx", type=Path, help="OV/EV code-signing certificate from a trusted CA")
    p.add_argument("--self-signed", action="store_true", help="Local test signing with a self-signed certificate")
    p.add_argument("--timestamp-url", default=TIMESTAMP_URL)
    p.add_argument("--verify-only", action="store_true")
    args = p.parse_args(argv)

    if sys.platform != "win32":
        print("Authenticode signing requires Windows.")
        return 1

    signtool = find_signtool()
    if args.verify_only:
        if signtool is None:
            signtool = bootstrap_signtool()
        return verify(args.exe, signtool, self_signed=args.self_signed)

    if not args.pfx and not args.self_signed:
        print("Use --pfx <cert.pfx> (with MM_SIGNING_PASSWORD) for trusted signing, or --self-signed for local testing.")
        return 2
    if args.pfx and args.self_signed:
        print("Choose either --pfx or --self-signed, not both.")
        return 2

    if signtool is None:
        print("Downloading pinned Microsoft SDK signtool...")
        signtool = bootstrap_signtool()
    try:
        thumbprint = create_self_signed_cert() if args.self_signed else None
        rc = sign(args.exe, signtool, pfx=args.pfx, thumbprint=thumbprint, timestamp_url=args.timestamp_url)
    except Exception as exc:
        print(f"[ERROR] {type(exc).__name__}: {exc}")
        return 1
    if rc == 0:
        if args.self_signed:
            print("Signed (self-signed, local testing only — NOT a trusted publisher).")
        else:
            print("Signed with the supplied certificate; verify the chain before distributing.")
        rc = verify(args.exe, signtool, self_signed=bool(args.self_signed))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
