"""Restrict local secret and state files to the current OS user (fail closed).

The application refuses to keep operating on a private directory or file when
the owner-only protection cannot be applied and verified. On Windows the DACL is
replaced with a single explicit ACE for the current user; directories get
``(OI)(CI)`` inheritance so newly created children (WAL/SHM sidecars, session
files, backups, logs) stay owner-only too.
"""

from __future__ import annotations

import logging
import os
import stat
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

_log = logging.getLogger("app.permissions")

_SID_PS = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"
)

# One PowerShell invocation applies and verifies the owner-only DACL for the
# target (file or full directory tree). Any failure throws -> non-zero exit.
_PROTECT_PS = r"""
$ErrorActionPreference = 'Stop'
$root = $env:MM_ACL_TARGET
$sid = $env:MM_ACL_SID
$sidObj = New-Object System.Security.Principal.SecurityIdentifier($sid)
$rootItem = Get-Item -LiteralPath $root -Force
$items = @($rootItem)
if ($rootItem.PSIsContainer) {
    $items += @(Get-ChildItem -LiteralPath $root -Recurse -Force -ErrorAction Stop)
}
$fullControl = [System.Security.AccessControl.FileSystemRights]::FullControl
$allow = [System.Security.AccessControl.AccessControlType]::Allow
$noProp = [System.Security.AccessControl.PropagationFlags]::None
foreach ($it in $items) {
    if ($it.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw 'reparse point' }
    $isDir = [bool]$it.PSIsContainer
    $acl = Get-Acl -LiteralPath $it.FullName
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($acl.Access)) { [void]$acl.RemoveAccessRuleAll($rule) }
    if ($isDir) {
        $flags = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    } else {
        $flags = [System.Security.AccessControl.InheritanceFlags]::None
    }
    $newRule = New-Object System.Security.AccessControl.FileSystemAccessRule($sidObj, $fullControl, $flags, $noProp, $allow)
    $acl.AddAccessRule($newRule)
    if ($isDir) {
        [System.IO.Directory]::SetAccessControl($it.FullName, $acl)
    } else {
        [System.IO.File]::SetAccessControl($it.FullName, $acl)
    }
}
foreach ($it in $items) {
    $isDir = [bool]$it.PSIsContainer
    $acl = Get-Acl -LiteralPath $it.FullName
    if (-not $acl.AreAccessRulesProtected) { throw 'not protected' }
    $rules = @($acl.Access)
    if ($rules.Count -ne 1) { throw 'unexpected ACE count' }
    $rule = $rules[0]
    $ruleSid = $rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
    if ($ruleSid -ne $sid) { throw 'unexpected principal' }
    if ($rule.AccessControlType -ne $allow) { throw 'unexpected ACE type' }
    if ($rule.IsInherited) { throw 'inherited ACE' }
    if ($rule.FileSystemRights -ne $fullControl) { throw 'unexpected rights' }
    $flagValue = [int]$rule.InheritanceFlags
    if ($isDir) {
        if (($flagValue -band 3) -ne 3) { throw 'missing inheritance flags' }
    } elseif ($flagValue -ne 0) {
        throw 'unexpected file inheritance flags'
    }
}
Write-Output 'OK'
"""


def _run(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            env=env,
        )
    except OSError as exc:
        raise PermissionError(f"Could not run permission tool: {type(exc).__name__}") from exc


@lru_cache(maxsize=1)
def _current_sid() -> str | None:
    if sys.platform != "win32":
        return None
    res = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _SID_PS])
    sid = (res.stdout or "").strip()
    if res.returncode != 0 or not sid.startswith("S-1-"):
        return None
    return sid


def _require_sid() -> str:
    sid = _current_sid()
    if not sid:
        raise PermissionError("Cannot determine current Windows user SID for private ACLs")
    return sid


def _protect_windows(path: Path, sid: str) -> None:
    env = dict(os.environ)
    env["MM_ACL_TARGET"] = str(path)
    env["MM_ACL_SID"] = sid
    res = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PROTECT_PS], env=env)
    if res.returncode != 0 or (res.stdout or "").strip() != "OK":
        _log.warning("owner-only ACL hardening failed for %s: %s", path.name, (res.stderr or "").strip()[:200])
        raise PermissionError("Could not apply and verify owner-only ACL on private path")


def _check_posix_mode(path: Path, expected: int) -> None:
    try:
        actual = stat.S_IMODE(os.lstat(path).st_mode)
    except OSError as exc:
        raise PermissionError("Could not read private path permissions") from exc
    if actual != expected:
        raise PermissionError("Private path permissions are not owner-only")


def _apply_posix_tree(root: Path) -> None:
    targets: list[tuple[Path, int]] = [(root, 0o700)]
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [*dirnames, *filenames]:
            child = Path(dirpath) / name
            if child.is_symlink():
                raise PermissionError("Refusing private directory containing a symlink")
            targets.append((child, 0o700 if child.is_dir() else 0o600))
    for path, mode in targets:
        try:
            os.chmod(path, mode)
        except OSError as exc:
            raise PermissionError("Could not restrict private path permissions") from exc
        _check_posix_mode(path, mode)


def restrict_private_file(path: Path | str) -> None:
    """Enforce owner-only access on one local secret/state file; raise on failure."""
    p = Path(path)
    if not p.exists():
        return
    if p.is_symlink():
        raise PermissionError("Refusing to protect a symlink as a private file")
    if sys.platform != "win32":
        try:
            os.chmod(p, 0o600)
        except OSError as exc:
            raise PermissionError("Could not restrict private file permissions") from exc
        _check_posix_mode(p, 0o600)
        return
    _protect_windows(p, _require_sid())


def restrict_private_dir(path: Path | str) -> None:
    """Enforce owner-only access on a private directory tree; raise on failure."""
    p = Path(path)
    if not p.is_dir():
        return
    if p.is_symlink():
        raise PermissionError("Refusing to protect a symlink as a private directory")
    if sys.platform != "win32":
        _apply_posix_tree(p)
        return
    _protect_windows(p, _require_sid())


def private_path_status(path: Path | str) -> bool:
    """Return True only when re-applying owner-only protection succeeds."""
    p = Path(path)
    if not p.exists():
        return False
    try:
        if p.is_dir():
            restrict_private_dir(p)
        else:
            restrict_private_file(p)
        return True
    except PermissionError:
        return False
