"""Private, resumable checkpoints for interrupted development workspaces."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tarfile
import uuid

from .objectives import ObjectiveError, validate_scope

MAX_CHECKPOINT_BYTES = 100_000_000


def _git(repo: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ObjectiveError("Checkpoint Git operation failed or timed out") from exc
    if result.returncode:
        raise ObjectiveError("Checkpoint Git operation failed")
    return result.stdout


def _private_dir(path: Path, *, new: bool = False) -> Path:
    path = Path(path).expanduser().absolute()
    if path.is_symlink() or (new and path.exists()) or not path.is_dir():
        raise ObjectiveError("Checkpoint directory must be existing, private, and non-symlink")
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ObjectiveError("Checkpoint directory must be owned and private; it is never chmodded")
    return path


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def capture_checkpoint(repository: Path, destination: Path) -> Path:
    """Capture exact Git HEAD, all refs, staged/unstaged diffs and safe untracked files.

    The output directory must be newly created by the caller under an existing
    owner-only parent. Unsafe/untracked secret-like paths and symlinks fail closed.
    """
    repo = Path(repository).expanduser().resolve()
    if not repo.is_dir() or not (_git(repo, "rev-parse", "--show-toplevel").decode().strip() == str(repo)):
        raise ObjectiveError("Checkpoint source must be the root of a Git checkout")
    out = Path(destination).expanduser().absolute()
    _private_dir(out.parent)
    if out.exists() or out.is_symlink():
        raise ObjectiveError("Checkpoint destination must be new")
    out.mkdir(mode=0o700)
    source_head = _git(repo, "rev-parse", "HEAD").decode().strip()
    branch = _git(repo, "branch", "--show-current").decode().strip()
    bundle = out / "history.bundle"
    staged = out / "staged.patch"
    unstaged = out / "unstaged.patch"
    for path, data in ((staged, _git(repo, "diff", "--cached", "--binary", "HEAD")),
                       (unstaged, _git(repo, "diff", "--binary"))):
        _write(path, data)
    completed = subprocess.run(["git", "-C", str(repo), "bundle", "create", str(bundle), "HEAD", "--all"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False)
    if completed.returncode:
        raise ObjectiveError("Git history bundle capture failed; partial checkpoint was preserved")
    verify = subprocess.run(["git", "bundle", "verify", str(bundle)], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60, check=False)
    if verify.returncode:
        raise ObjectiveError("Git history bundle verification failed; partial checkpoint was preserved")
    untracked_raw = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    untracked = []
    total = bundle.stat().st_size + staged.stat().st_size + unstaged.stat().st_size
    if total > MAX_CHECKPOINT_BYTES:
        raise ObjectiveError("Checkpoint exceeds the bounded artifact size")
    for raw in untracked_raw.split(b"\0"):
        if not raw:
            continue
        try:
            rel = validate_scope(raw.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, ObjectiveError) as exc:
            raise ObjectiveError("Checkpoint contains an unsafe or non-UTF-8 untracked path") from exc
        source = repo.joinpath(*PurePosixPath(rel).parts)
        if source.is_symlink() or not source.is_file():
            raise ObjectiveError("Checkpoint refuses symlink or special untracked files")
        info = source.stat()
        if info.st_size > MAX_CHECKPOINT_BYTES or total + info.st_size > MAX_CHECKPOINT_BYTES:
            raise ObjectiveError("Checkpoint exceeds the bounded artifact size")
        saved = out / "untracked" / rel
        saved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = source.read_bytes()
        _write(saved, data)
        total += len(data)
        untracked.append({"path": rel, "sha256": hashlib.sha256(data).hexdigest(),
                          "size": len(data), "mode": stat.S_IMODE(info.st_mode)})
    # Detect edits that raced capture; preserve rather than claim a coherent point-in-time image.
    if (_git(repo, "rev-parse", "HEAD").decode().strip() != source_head
            or _git(repo, "branch", "--show-current").decode().strip() != branch):
        raise ObjectiveError("Source HEAD or branch changed during checkpoint capture; partial artifacts were preserved")
    if _git(repo, "diff", "--cached", "--binary", "HEAD") != staged.read_bytes() or _git(repo, "diff", "--binary") != unstaged.read_bytes():
        raise ObjectiveError("Tracked source changed during checkpoint capture; partial artifacts were preserved")
    if _git(repo, "ls-files", "--others", "--exclude-standard", "-z") != untracked_raw:
        raise ObjectiveError("Untracked inventory changed during checkpoint capture; partial artifacts were preserved")
    for record in untracked:
        if _digest(repo.joinpath(*PurePosixPath(record["path"]).parts)) != record["sha256"]:
            raise ObjectiveError("Untracked content changed during checkpoint capture; partial artifacts were preserved")
    manifest = {"schema_version": 1, "head": source_head, "branch": branch,
                "bundle_sha256": _digest(bundle), "staged_patch_sha256": _digest(staged),
                "unstaged_patch_sha256": _digest(unstaged), "untracked": untracked,
                "artifact_bytes": total}
    _write(out / "checkpoint.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    return out / "checkpoint.json"


def restore_checkpoint(manifest_path: Path, destination: Path) -> Path:
    """Restore a checkpoint into a new independent no-remote Git checkout."""
    manifest_path = Path(manifest_path).expanduser()
    root = _private_dir(manifest_path.parent)
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ObjectiveError("Checkpoint manifest must be a regular non-symlink file")
    info = manifest_path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ObjectiveError("Checkpoint manifest must be owned and private")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ObjectiveError("Checkpoint manifest is invalid") from exc
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ObjectiveError("Unsupported checkpoint manifest")
    bundle, staged, unstaged = (root / "history.bundle", root / "staged.patch", root / "unstaged.patch")
    for path, key in ((bundle, "bundle_sha256"), (staged, "staged_patch_sha256"),
                      (unstaged, "unstaged_patch_sha256")):
        if path.is_symlink() or not path.is_file() or _digest(path) != manifest.get(key):
            raise ObjectiveError("Checkpoint artifact is missing or its digest does not match")
    out = Path(destination).expanduser().absolute()
    _private_dir(out.parent)
    if out.exists() or out.is_symlink():
        raise ObjectiveError("Restore destination must be new")
    result = subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", str(bundle), str(out)],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False)
    if result.returncode:
        raise ObjectiveError("Checkpoint bundle import failed; partial destination was preserved")
    if _git(out, "rev-parse", "HEAD").decode().strip() != manifest.get("head"):
        raise ObjectiveError("Restored bundle HEAD differs from the checkpoint manifest")
    remotes = _git(out, "remote").decode().splitlines()
    for remote in remotes:
        _git(out, "remote", "remove", remote)
    for patch, index in ((staged, True), (unstaged, False)):
        if patch.stat().st_size:
            argv = ["git", "-C", str(out), "apply", "--binary"]
            if index:
                argv.append("--index")
            argv.append(str(patch))
            applied = subprocess.run(argv,
                                     stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
            if applied.returncode:
                raise ObjectiveError("Checkpoint patch recovery failed; partial destination was preserved")
    for record in manifest.get("untracked", []):
        rel = validate_scope(record["path"])
        source = root / "untracked" / rel
        if source.is_symlink() or not source.is_file() or _digest(source) != record.get("sha256"):
            raise ObjectiveError("Checkpoint untracked artifact is missing or its digest does not match")
        target = out.joinpath(*PurePosixPath(rel).parts)
        if target.exists() or target.is_symlink():
            raise ObjectiveError("Checkpoint untracked path would overwrite a restored tracked file")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(record["mode"] & 0o700)
    if _git(out, "remote").strip():
        raise ObjectiveError("Restored checkpoint unexpectedly contains a Git remote")
    return out


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
