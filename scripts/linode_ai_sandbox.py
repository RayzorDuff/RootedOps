#!/usr/bin/env python3
"""Idempotently reconcile and qualify Ubuntu Linode AI Bubblewrap prerequisites."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from typing import Callable

SOURCE = Path("/usr/share/apparmor/extra-profiles/bwrap-userns-restrict")
DEST = Path("/etc/apparmor.d/bwrap-userns-restrict")
RECEIPT = Path("/var/lib/rootedops/mac-ai/linux-sandbox-qualification.json")
ACCOUNTS = ("ai-edanks", "ai-dank", "ai-rooted")
PACKAGES = ("bubblewrap", "apparmor-profiles")
EXPECTED_PROFILES = ("bwrap", "unpriv_bwrap")
SYSCTL = "kernel.apparmor_restrict_unprivileged_userns"


class QualificationError(RuntimeError):
    pass


def command(argv: list[str], *, capture: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=capture, text=True, check=False)


def _run(runner: Callable, argv: list[str]) -> subprocess.CompletedProcess[str]:
    result = runner(argv, capture=True)
    if result.returncode:
        detail = (result.stderr or "").strip()[:400]
        raise QualificationError(f"Command failed ({argv[0]}): {detail or result.returncode}")
    return result


def _profile_names(status: str) -> set[str]:
    found: set[str] = set()
    for line in status.splitlines():
        value = re.sub(r"\s+\((?:enforce|complain|kill|unconfined)\)\s*$", "", line.strip())
        value = value.rsplit(" ", 1)[-1]
        if value in EXPECTED_PROFILES:
            found.add(value)
        if value.endswith("//unpriv_bwrap"):
            found.add("unpriv_bwrap")
    return found


def _ownership_mode(path: Path) -> tuple[int, int, int]:
    info = path.stat()
    return info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


def _loaded_profiles(root: Path) -> set[str]:
    path = root / "sys/kernel/security/apparmor/profiles"
    if path.is_symlink() or not path.is_file():
        raise QualificationError("AppArmor loaded-profile inventory is unavailable")
    return _profile_names(path.read_text(encoding="utf-8"))


def _private_json(path: Path, value: dict, *, trusted_root: Path = Path("/")) -> None:
    trusted_root = trusted_root.resolve()
    lexical = Path(os.path.abspath(path))
    try:
        relative = lexical.relative_to(Path(os.path.abspath(trusted_root)))
    except ValueError as exc:
        raise QualificationError("Qualification receipt is outside the managed root") from exc
    path = trusted_root / relative
    current = trusted_root
    for component in relative.parent.parts:
        current /= component
        try:
            current.lstat()
        except FileNotFoundError:
            current.mkdir(mode=0o700)
        if current.is_symlink() or not current.is_dir():
            raise QualificationError("Qualification receipt path contains an unsafe component")
    parent_info = path.parent.stat()
    if parent_info.st_uid != os.getuid() or stat.S_IMODE(parent_info.st_mode) & 0o077:
        raise QualificationError("Qualification receipt directory must be owned and private")
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file():
            raise QualificationError("Qualification receipt target is not a regular file")
        info = path.stat()
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise QualificationError("Existing qualification receipt is not owned and private")
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise QualificationError("Existing qualification receipt is not valid JSON") from exc
        if existing.get("schema") != 1 or existing.get("purpose") != "rootedops-linode-ai-sandbox":
            raise QualificationError("Existing qualification receipt belongs to another purpose")
    fd, temp_name = tempfile.mkstemp(prefix=".linux-sandbox-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
        os.chmod(path, 0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def reconcile(*, root: Path = Path("/"), runner: Callable = command, now: Callable = dt.datetime.now) -> dict:
    """Install distro packages/profile safely and qualify all dedicated AI accounts."""
    if os.geteuid() != 0:
        raise QualificationError("Run reconciliation as root")
    os_release = (root / "etc/os-release").read_text(encoding="utf-8")
    fields = dict(line.split("=", 1) for line in os_release.splitlines() if "=" in line)
    if fields.get("ID", "").strip('"') != "ubuntu" or fields.get("VERSION_ID", "").strip('"') != "24.04":
        raise QualificationError("Supported Linode AI host is Ubuntu 24.04 LTS")
    if _run(runner, ["sysctl", "-n", SYSCTL]).stdout.strip() != "1":
        raise QualificationError(f"{SYSCTL} must remain enabled (=1); no sysctl change is made")

    _run(runner, ["apt-get", "update"])
    _run(runner, ["apt-get", "install", "-y", *PACKAGES])
    source = root / str(SOURCE).lstrip("/")
    dest = root / str(DEST).lstrip("/")
    if source.is_symlink() or not source.is_file():
        raise QualificationError("Distribution-provided Bubblewrap AppArmor profile is missing or unsafe")
    profile = source.read_bytes()
    for name in EXPECTED_PROFILES:
        if not re.search(r"^\s*profile\s+" + re.escape(name) + r"(?:\s|/)", profile.decode("utf-8", "strict"), re.M):
            raise QualificationError(f"Distribution profile does not define required profile {name}")

    confdir = root / "etc/apparmor.d"
    for candidate in confdir.glob("*bwrap*"):
        if candidate == dest:
            continue
        if candidate.is_symlink() or not candidate.is_file():
            raise QualificationError(f"Unsafe possible conflicting AppArmor profile: {candidate.name}")
        content = candidate.read_text(encoding="utf-8", errors="strict")
        if any(re.search(r"^\s*profile\s+" + re.escape(name) + r"(?:\s|/)", content, re.M) for name in EXPECTED_PROFILES):
            raise QualificationError(f"Conflicting operator AppArmor profile exists: {candidate}")

    loaded = _loaded_profiles(root)
    if not dest.exists() and loaded.intersection(EXPECTED_PROFILES):
        raise QualificationError("Bubblewrap profiles are already loaded without the managed distro file; preserving active policy")
    installed = False
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink() or not dest.is_file():
            raise QualificationError("AppArmor destination is not a regular file; refusing to replace it")
        if dest.read_bytes() != profile:
            raise QualificationError("Existing AppArmor destination differs from the distro profile; preserving operator changes")
        if _ownership_mode(dest) != (0, 0, 0o644):
            raise QualificationError("Existing AppArmor destination must already be root:root mode 0644; preserving it")
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
        with os.fdopen(fd, "wb") as stream:
            stream.write(profile)
        os.chown(dest, 0, 0)
        os.chmod(dest, 0o644)
        installed = True

    if loaded != set(EXPECTED_PROFILES):
        if loaded.intersection(EXPECTED_PROFILES):
            raise QualificationError("Only some required Bubblewrap profiles are loaded; refusing to replace an active profile")
        _run(runner, ["apparmor_parser", "-a", str(DEST)])
        loaded = _loaded_profiles(root)
    if loaded != set(EXPECTED_PROFILES):
        raise QualificationError("Loaded AppArmor profiles do not include both bwrap and unpriv_bwrap")

    package_versions = {}
    for package in PACKAGES:
        package_versions[package] = _run(runner, ["dpkg-query", "-W", "-f=${Version}", package]).stdout.strip()
    results = {}
    for account in ACCOUNTS:
        if _run(runner, ["id", "-u", account]).stdout.strip() == "":
            raise QualificationError(f"Required dedicated account is missing: {account}")
        probe = runner(["runuser", "-u", account, "--", "/usr/bin/bwrap", "--unshare-all", "--die-with-parent",
                        "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "/usr/bin/true"], capture=True)
        results[account] = {"exit_code": probe.returncode, "passed": probe.returncode == 0}
        if probe.returncode:
            raise QualificationError(f"Bubblewrap isolation probe failed for {account}")
    if _run(runner, ["sysctl", "-n", SYSCTL]).stdout.strip() != "1":
        raise QualificationError(f"{SYSCTL} changed during qualification; required value is 1")

    result = {
        "schema": 1,
        "purpose": "rootedops-linode-ai-sandbox",
        "qualified_at": now(dt.timezone.utc).isoformat(),
        "distribution": "Ubuntu 24.04",
        "packages": package_versions,
        "profile": {"source": str(SOURCE), "destination": str(DEST),
                    "sha256": hashlib.sha256(profile).hexdigest(), "installed_this_run": installed,
                    "owner": "root:root", "mode": "0644"},
        "loaded_profiles": sorted(loaded),
        "kernel.apparmor_restrict_unprivileged_userns": "1",
        "account_probes": results,
        "native_agent_sandbox_acceptance": "separate and not implied",
    }
    _private_json(root.resolve() / str(RECEIPT).lstrip("/"), result, trusted_root=root)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("reconcile",), help="Install/verify packages and profile, then qualify accounts")
    args = parser.parse_args()
    try:
        result = reconcile()
    except (OSError, QualificationError, subprocess.SubprocessError) as exc:
        print(f"FAIL: {exc}", file=__import__("sys").stderr)
        return 1
    print("PASS: Linux Bubblewrap prerequisites qualified; private evidence: " + str(RECEIPT))
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
