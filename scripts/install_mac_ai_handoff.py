#!/usr/bin/env python3
"""Non-destructive user-level installer for mac-ai-handoff."""

import argparse
import os
from pathlib import Path
import stat
import sys
from typing import Optional

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import ollama_handoff  # noqa: E402

MARKER = "# Managed by RootedOps mac-ai-handoff installer"
COMMAND_NAME = "mac-ai-handoff"


class InstallerError(RuntimeError):
    """Raised when an installation or verification check fails."""


def _check_safe_dir(path: Path, create: bool = False) -> None:
    if path.is_symlink():
        raise InstallerError(f"Refusing symlinked directory: {path}")
    if path.exists():
        if not path.is_dir():
            raise InstallerError(f"Expected directory, found non-directory: {path}")
        st = os.lstat(path)
        if st.st_uid != os.getuid():
            raise InstallerError(f"Directory not owned by current user: {path}")
    elif create:
        path.mkdir(parents=True, mode=0o700)
        st = os.lstat(path)
        if st.st_uid != os.getuid():
            raise InstallerError(f"Created directory not owned by current user: {path}")


def init_private_receipt_dir(receipt_dir: Path) -> None:
    """Initialize private receipt directory with 0700 permissions and ownership/symlink checks."""
    _check_safe_dir(receipt_dir, create=True)
    os.chmod(receipt_dir, 0o700)
    mode = stat.S_IMODE(os.lstat(receipt_dir).st_mode)
    if mode != 0o700:
        raise InstallerError(f"Receipt directory {receipt_dir} must have 0700 permissions (got {oct(mode)})")


def _render_wrapper(repo_root: Path) -> str:
    target = (repo_root / "scripts" / "mac_ai_handoff.py").resolve()
    return (
        "#!/usr/bin/env bash\n"
        f"{MARKER}\n"
        "set -euo pipefail\n"
        f'exec python3 "{target}" "$@"\n'
    )


def _is_managed_wrapper(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return MARKER in content


def install_command(
    bin_dir: Path,
    repo_root: Path,
    receipt_dir: Path,
    *,
    upgrade: bool = False,
) -> Path:
    """Install or upgrade mac-ai-handoff in bin_dir without overwriting unrelated commands."""
    entrypoint = (repo_root / "scripts" / "mac_ai_handoff.py").resolve()
    if not entrypoint.is_file():
        raise InstallerError(f"RootedOps entrypoint not found: {entrypoint}")

    if bin_dir.is_symlink():
        raise InstallerError(f"Refusing symlinked bin directory: {bin_dir}")
    if not bin_dir.exists():
        bin_dir.mkdir(parents=True, mode=0o755)
    elif not bin_dir.is_dir():
        raise InstallerError(f"Expected bin directory, found non-directory: {bin_dir}")
    if os.lstat(bin_dir).st_uid != os.getuid():
        raise InstallerError(f"Bin directory not owned by current user: {bin_dir}")

    dest = bin_dir / COMMAND_NAME
    if dest.exists() or dest.is_symlink():
        if not _is_managed_wrapper(dest):
            raise InstallerError(
                f"Refusing to overwrite unrelated command at {dest}"
            )
        if not upgrade:
            raise InstallerError(
                f"{dest} is already installed; use 'upgrade' to update it"
            )

    init_private_receipt_dir(receipt_dir)

    wrapper_text = _render_wrapper(repo_root)
    tmp_path = bin_dir / f".{COMMAND_NAME}.tmp.{os.getpid()}"
    try:
        tmp_path.write_text(wrapper_text, encoding="utf-8")
        os.chmod(tmp_path, 0o755)
        os.replace(tmp_path, dest)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return dest


def verify_installation(bin_dir: Path, receipt_dir: Path) -> list[str]:
    """Verify mac-ai-handoff installation and private receipt directory."""
    checks: list[str] = []
    dest = bin_dir / COMMAND_NAME
    if not dest.exists():
        raise InstallerError(f"Installed command not found: {dest}")
    if not _is_managed_wrapper(dest):
        raise InstallerError(f"Command at {dest} is not managed by RootedOps installer")
    if not os.access(dest, os.X_OK):
        raise InstallerError(f"Command at {dest} is not executable")
    checks.append(f"wrapper-ok:{dest}")

    _check_safe_dir(receipt_dir, create=False)
    if not receipt_dir.exists():
        raise InstallerError(f"Private receipt directory not found: {receipt_dir}")
    mode = stat.S_IMODE(os.lstat(receipt_dir).st_mode)
    if mode != 0o700:
        raise InstallerError(f"Private receipt directory {receipt_dir} has mode {oct(mode)}, expected 0700")
    checks.append(f"receipt-dir-ok:{receipt_dir}")
    return checks


def uninstall_command(bin_dir: Path) -> bool:
    """Remove mac-ai-handoff only if managed by this installer."""
    dest = bin_dir / COMMAND_NAME
    if not dest.exists() and not dest.is_symlink():
        return False
    if not _is_managed_wrapper(dest):
        raise InstallerError(f"Refusing to remove unrelated command at {dest}")
    dest.unlink()
    return True


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="install_mac_ai_handoff",
        description="Non-destructive user-level installer for mac-ai-handoff",
    )
    parser.add_argument(
        "action",
        choices=("install", "upgrade", "verify", "uninstall"),
        help="installer action",
    )
    parser.add_argument(
        "--bin-dir",
        type=Path,
        default=Path.home() / ".local" / "bin",
        help="target user bin directory (default: ~/.local/bin)",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=DEFAULT_REPO_ROOT,
        help="RootedOps repository root",
    )
    parser.add_argument(
        "--receipt-dir",
        type=Path,
        default=None,
        help="private receipt directory (default: RootedOps private log dir)",
    )
    args = parser.parse_args(argv)
    receipt_dir = args.receipt_dir or ollama_handoff.private_log_dir()

    try:
        if args.action == "install":
            dest = install_command(args.bin_dir, args.repo_root, receipt_dir, upgrade=False)
            print(f"Installed {dest}")
        elif args.action == "upgrade":
            dest = install_command(args.bin_dir, args.repo_root, receipt_dir, upgrade=True)
            print(f"Upgraded {dest}")
        elif args.action == "verify":
            checks = verify_installation(args.bin_dir, receipt_dir)
            for c in checks:
                print(c)
        elif args.action == "uninstall":
            removed = uninstall_command(args.bin_dir)
            print("Uninstalled" if removed else "Not installed")
    except InstallerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
