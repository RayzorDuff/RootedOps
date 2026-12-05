#!/usr/bin/env python3
"""Non-destructive user-level installer for mac-ai-handoff."""

import argparse
import hashlib
import json
import shlex
import subprocess
import tempfile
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
from mac_ai.safety import safe_directory, atomic_private
from mac_ai.schema import ContractError

MARKER = "# Managed by RootedOps mac-ai-handoff installer"
COMMAND_NAME = "mac-ai-handoff"


class InstallerError(RuntimeError):
    """Raised when an installation or verification check fails."""


def _check_safe_dir(path: Path, create: bool = False) -> None:
    if any(p.is_symlink() for p in [path.absolute(), *path.absolute().parents]):
        raise InstallerError("Symlink in managed directory path")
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
    target = repo_root / "scripts" / "mac_ai_handoff.py"
    return ("#!/usr/bin/env bash\n" + MARKER + "\nset -euo pipefail\n" +
            "exec python3 " + shlex.quote(str(target)) + ' "$@"\n')


def _snapshot(bin_dir: Path, repo_root: Path):
    def git(*args):
        return subprocess.run(['git', '-C', str(repo_root), *args], check=True,
                              capture_output=True).stdout
    revision = git('rev-parse', 'HEAD').decode().strip()
    # Install exact committed bytes, never mutable source or untracked files.
    tree = git('ls-tree', '-rz', 'HEAD', 'scripts/mac_ai',
               'scripts/mac_ai_handoff.py', 'scripts/ollama_handoff.py')
    store = safe_directory(bin_dir.parent / 'share/rootedops-mac-ai')
    target = store / revision
    manifest = {'revision': revision, 'files': {}}
    entries = []
    for entry in tree.split(b'\0'):
        if not entry:
            continue
        metadata, raw_path = entry.split(b'\t', 1)
        mode, kind, oid = metadata.decode().split()
        path = raw_path.decode()
        if kind != 'blob' or mode not in ('100644', '100755'):
            raise InstallerError('Install source must contain only regular files')
        data = git('cat-file', 'blob', oid)
        manifest['files'][path] = hashlib.sha256(data).hexdigest()
        entries.append((path, data))
    if 'scripts/mac_ai_handoff.py' not in manifest['files']:
        raise InstallerError('Committed entrypoint missing')
    if not target.exists():
        staging = Path(tempfile.mkdtemp(prefix='.install-', dir=store))
        try:
            for path, data in entries:
                dest = staging / path
                dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                dest.write_bytes(data)
                dest.chmod(0o600)
            (staging / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
            (staging / 'manifest.json').chmod(0o600)
            os.rename(staging, target)
        finally:
            if staging.exists():
                import shutil
                shutil.rmtree(staging)
    _verify_snapshot(target, manifest)
    return target, manifest


def _verify_snapshot(target, expected=None):
    safe_directory(target, create=False)
    if (target / 'manifest.json').is_symlink():
        raise InstallerError('Symlinked installation manifest')
    manifest = json.loads((target / 'manifest.json').read_text())
    if expected is not None and manifest != expected:
        raise InstallerError('Installation manifest differs from committed source')
    if manifest.get('revision') != target.name:
        raise InstallerError('Installation revision mismatch')
    for name, digest in manifest['files'].items():
        if Path(name).is_absolute() or '..' in Path(name).parts:
            raise InstallerError('Invalid installation manifest path')
        dest = target / name
        if dest.is_symlink() or hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
            raise InstallerError('Installed source integrity verification failed')
    return manifest


def _is_managed_wrapper(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return content.startswith("#!/usr/bin/env bash\n" + MARKER + "\n") and path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o022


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

    for component in [bin_dir, *bin_dir.absolute().parents]:
        if component.is_symlink():
            raise InstallerError("Symlink in bin directory path")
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

    if bin_dir.stat().st_mode & 0o022:
        raise InstallerError("Bin directory must not be group/world writable")
    init_private_receipt_dir(receipt_dir)

    snapshot, manifest = _snapshot(bin_dir, repo_root)
    wrapper_text = _render_wrapper(snapshot)
    # Preserve the prior managed wrapper for an atomic rollback.
    state = safe_directory(bin_dir.parent / 'share/rootedops-mac-ai')
    if dest.exists():
        atomic_private(state / 'previous-wrapper', dest.read_text())
    fd, name = tempfile.mkstemp(prefix='.mac-ai-wrapper-', dir=bin_dir)
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(wrapper_text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(name, 0o755)
        os.replace(name, dest)
    finally:
        Path(name).unlink(missing_ok=True)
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
    text = dest.read_text()
    command = shlex.split(text.splitlines()[-1])
    if len(command) != 4 or command[:2] != ['exec', 'python3'] or command[-1] != '$@':
        raise InstallerError('Wrapper target cannot be verified; upgrade required')
    target = Path(command[2]).parent.parent
    manifest = _verify_snapshot(target)
    if text != _render_wrapper(target):
        raise InstallerError('Wrapper differs from managed template')
    checks.append(f"revision:{manifest['revision']}")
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
        choices=("install", "upgrade", "verify", "rollback", "uninstall"),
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
        elif args.action == "rollback":
            dest = args.bin_dir / COMMAND_NAME
            if not _is_managed_wrapper(dest):
                raise InstallerError('Refusing unrelated wrapper')
            previous = safe_directory(args.bin_dir.parent / 'share/rootedops-mac-ai', create=False) / 'previous-wrapper'
            content = previous.read_text()
            command = shlex.split(content.splitlines()[-1])
            target = Path(command[2]).parent.parent
            _verify_snapshot(target)
            if content != _render_wrapper(target):
                raise InstallerError('Previous wrapper is not an immutable installation')
            fd, name = tempfile.mkstemp(prefix='.mac-ai-rollback-', dir=args.bin_dir)
            with os.fdopen(fd, 'w') as handle:
                handle.write(content)
            os.chmod(name, 0o755)
            os.replace(name, dest)
            print('Rolled back managed wrapper; retained all versions and reports')
        elif args.action == "uninstall":
            removed = uninstall_command(args.bin_dir)
            print("Uninstalled" if removed else "Not installed")
    except (InstallerError, ContractError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
