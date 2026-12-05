"""SSH-based remote execution transport, strict host verification, and scoped workspace sync."""

from dataclasses import dataclass
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
from typing import Any, Optional

import ollama_handoff

from .eligibility import AUTH_PROFILE_ACCOUNTS
from .safety import safe_directory
from .schema import ContractError

HOST_RE = re.compile(r"^[A-Za-z0-9._-]+$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
DEFAULT_REMOTE_CONFIG_REL = Path("Library/Application Support/RootedOps/MacAI/remote-profiles.json")
MAX_TAR_BYTES = 30_000_000


@dataclass(frozen=True)
class RemoteProfileConfig:
    """Validated non-secret remote execution configuration for one profile."""

    profile_id: str
    host: str
    port: int
    linux_user: str
    ssh_identity_file: Path
    known_hosts_file: Optional[Path] = None
    attested_account: Optional[str] = None

    @property
    def target(self) -> str:
        return f"{self.linux_user}@{self.host}"


def resolve_remote_config_path() -> Path:
    """Resolve the private operator remote-profiles.json path."""
    override = os.environ.get("MAC_AI_REMOTE_CONFIG")
    if override:
        return Path(override).expanduser()
    return Path.home() / DEFAULT_REMOTE_CONFIG_REL


def _validate_private_file(path: Path, label: str) -> Path:
    resolved = path.expanduser()
    if resolved.is_symlink():
        raise ContractError(f"{label} must not be a symlink")
    if not resolved.exists() or not resolved.is_file():
        raise ContractError(f"{label} does not exist: {resolved}")
    info = resolved.stat()
    if info.st_uid != os.getuid():
        raise ContractError(f"{label} must be owned by current user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ContractError(f"{label} must have private permissions (0600)")
    return resolved


def load_remote_profile(
    profile_id: str,
    config_path: Optional[Path] = None,
) -> RemoteProfileConfig:
    """Load and validate a single remote execution profile without reading key contents."""
    normalized = (profile_id or "").strip().lower()
    if normalized not in AUTH_PROFILE_ACCOUNTS:
        raise ContractError(
            f"Remote execution requires an explicit profile ({', '.join(AUTH_PROFILE_ACCOUNTS)}); got '{profile_id}'"
        )

    cfg_path = (config_path or resolve_remote_config_path()).expanduser()
    safe_directory(cfg_path.parent, create=False)
    _validate_private_file(cfg_path, "Remote profile configuration")

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContractError("Could not parse remote profile configuration JSON") from exc
    if not isinstance(raw, dict):
        raise ContractError("Remote profile configuration must be a JSON object")

    profiles = raw.get("profiles")
    if not isinstance(profiles, dict) or normalized not in profiles:
        raise ContractError(f"Profile '{normalized}' is not configured in {cfg_path}")
    entry = profiles[normalized]
    if not isinstance(entry, dict):
        raise ContractError(f"Profile '{normalized}' entry must be a JSON object")

    host = entry.get("host", raw.get("host"))
    if not isinstance(host, str) or not host.strip() or not HOST_RE.fullmatch(host.strip()):
        raise ContractError("Remote profile requires a valid hostname or IP in 'host'")
    host = host.strip()

    port = entry.get("port", raw.get("port", 22))
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ContractError("Remote profile 'port' must be an integer between 1 and 65535")

    expected_user = AUTH_PROFILE_ACCOUNTS[normalized]
    linux_user = entry.get("linux_user", expected_user)
    if linux_user != expected_user:
        raise ContractError(
            f"Profile '{normalized}' must map to Linux account '{expected_user}', not '{linux_user}'"
        )

    identity_raw = entry.get("ssh_identity_file")
    if not isinstance(identity_raw, str) or not identity_raw.strip():
        raise ContractError(f"Profile '{normalized}' requires 'ssh_identity_file'")
    identity_file = _validate_private_file(Path(identity_raw), "SSH identity file")

    known_hosts_raw = entry.get("known_hosts_file", raw.get("known_hosts_file"))
    known_hosts_file: Optional[Path] = None
    if known_hosts_raw is not None:
        if not isinstance(known_hosts_raw, str) or not known_hosts_raw.strip():
            raise ContractError("known_hosts_file must be a nonempty path when set")
        kh = Path(known_hosts_raw).expanduser()
        if kh.is_symlink() or not kh.is_file():
            raise ContractError("known_hosts_file must be an existing regular file")
        known_hosts_file = kh

    attested = entry.get("attested_account")
    if attested is not None and (not isinstance(attested, str) or not attested.strip()):
        raise ContractError("attested_account must be a nonempty string when set")

    return RemoteProfileConfig(
        profile_id=normalized,
        host=host,
        port=port,
        linux_user=linux_user,
        ssh_identity_file=identity_file,
        known_hosts_file=known_hosts_file,
        attested_account=attested.strip() if isinstance(attested, str) else None,
    )


def find_ssh_binary() -> str:
    """Locate the ssh client binary on PATH."""
    binary = shutil.which("ssh")
    if not binary:
        raise ContractError("OpenSSH client (ssh) is required on PATH")
    return binary


def build_ssh_base_command(profile: RemoteProfileConfig) -> list[str]:
    """Build a strict, batch-mode, public-key-only SSH command with no agent forwarding."""
    cmd = [
        find_ssh_binary(),
        "-T",
        "-o", "RequestTTY=no",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "PubkeyAuthentication=yes",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no",
        "-o", "ForwardAgent=no",
        "-o", "ForwardX11=no",
        "-o", "PermitLocalCommand=no",
        "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3",
        "-p", str(profile.port),
        "-i", str(profile.ssh_identity_file),
    ]
    if profile.known_hosts_file is not None:
        cmd.extend(["-o", f"UserKnownHostsFile={profile.known_hosts_file}"])
    cmd.append(profile.target)
    return cmd


def run_ssh_command(
    profile: RemoteProfileConfig,
    remote_command: str,
    *,
    stdin_bytes: bytes = b"",
    timeout: int = 30,
) -> subprocess.CompletedProcess[bytes]:
    """Run a single remote command over strict SSH with bounded output capture."""
    cmd = [*build_ssh_base_command(profile), remote_command]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(Path.home()),
    }
    return ollama_handoff.execute(
        cmd,
        cwd=str(Path.home()),
        env=env,
        prompt=stdin_bytes,
        timeout=timeout,
    )


def probe_remote_identity(profile: RemoteProfileConfig, *, timeout: int = 20) -> str:
    """Verify remote Linux identity matches the configured profile account."""
    proc = run_ssh_command(profile, "id -un", timeout=timeout)
    if proc.returncode != 0:
        raise ContractError(f"SSH identity check failed (exit {proc.returncode})")
    actual = proc.stdout.decode("utf-8", errors="replace").strip()
    if actual != profile.linux_user:
        raise ContractError(
            f"Remote Linux identity '{actual}' does not match expected '{profile.linux_user}'"
        )
    return actual


def pack_directory_to_tar_bytes(directory: Path) -> bytes:
    """Serialize regular files and directories in directory into a safe tar archive."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for path in sorted(directory.rglob("*")):
            rel = path.relative_to(directory).as_posix()
            if path.is_symlink():
                raise ContractError(f"Refusing symlink in workspace transfer: {rel}")
            if path.is_dir():
                info = tarfile.TarInfo(name=rel)
                info.type = tarfile.DIRTYPE
                info.mode = 0o700
                tf.addfile(info)
            elif path.is_file():
                data = path.read_bytes()
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mode = 0o700 if (path.stat().st_mode & 0o100) else 0o600
                tf.addfile(info, io.BytesIO(data))
            if buf.tell() > MAX_TAR_BYTES:
                raise ContractError("Workspace transfer exceeds size limit")
    return buf.getvalue()


def unpack_tar_bytes_to_directory(tar_bytes: bytes, dest: Path) -> None:
    """Safely extract regular files and directories from tar_bytes into dest."""
    if len(tar_bytes) > MAX_TAR_BYTES:
        raise ContractError("Returned workspace archive exceeds size limit")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest_resolved = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as tf:
        for member in tf.getmembers():
            raw_name = member.name
            while raw_name.startswith("./"):
                raw_name = raw_name[2:]
            if not raw_name or raw_name == ".":
                continue
            parts = PurePosixPath(raw_name).parts
            if member.name.startswith("/") or ".." in parts:
                raise ContractError(f"Unsafe path in returned archive: {member.name}")
            if any(p in (".git", ".ssh", ".aws", ".codex") for p in parts):
                continue
            target = (dest_resolved / raw_name).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ContractError(f"Path escape in returned archive: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True, mode=0o700)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                target.write_bytes(extracted.read())
                target.chmod(0o700 if (member.mode & 0o100) else 0o600)
            else:
                raise ContractError(f"Refusing non-regular archive member: {member.name}")


def remote_run_relpath(run_id: str) -> str:
    """Return the safe relative path under remote $HOME for a per-assignment workspace."""
    if run_id in (".", "..") or not RUN_ID_RE.fullmatch(run_id):
        raise ContractError("Invalid run_id for remote workspace")
    return f".local/share/rootedops-mac-ai/runs/{run_id}"


def prepare_remote_workspace(
    profile: RemoteProfileConfig,
    run_id: str,
    local_work: Path,
    *,
    timeout: int = 30,
) -> str:
    """Create a private per-assignment remote workspace and transfer scoped files."""
    rel = remote_run_relpath(run_id)
    tar_bytes = pack_directory_to_tar_bytes(local_work)
    quoted_rel = shlex.quote(rel)
    cmd = (
        f"umask 077 && mkdir -p \"$HOME\"/{quoted_rel}/workspace \"$HOME\"/{quoted_rel}/state "
        f"&& chmod 700 \"$HOME\"/{quoted_rel} \"$HOME\"/{quoted_rel}/workspace \"$HOME\"/{quoted_rel}/state"
    )
    if tar_bytes:
        cmd += f" && tar -xf - -C \"$HOME\"/{quoted_rel}/workspace"
    proc = run_ssh_command(profile, cmd, stdin_bytes=tar_bytes, timeout=timeout)
    if proc.returncode != 0:
        raise ContractError(f"Failed to prepare remote workspace (exit {proc.returncode})")
    return rel


def retrieve_remote_workspace(
    profile: RemoteProfileConfig,
    remote_rel: str,
    local_dest: Path,
    *,
    timeout: int = 30,
) -> None:
    """Retrieve workspace files from remote host without Git metadata or credentials."""
    quoted_rel = shlex.quote(remote_rel)
    cmd = (
        f"tar -cf - --exclude=.git --exclude=.ssh --exclude=.codex "
        f"-C \"$HOME\"/{quoted_rel}/workspace ."
    )
    proc = run_ssh_command(profile, cmd, timeout=timeout)
    if proc.returncode != 0:
        raise ContractError(f"Failed to retrieve remote workspace (exit {proc.returncode})")
    if getattr(proc, "stdout_truncated", False):
        raise ContractError("Returned workspace archive was truncated; remote workspace retained")
    unpack_tar_bytes_to_directory(proc.stdout, local_dest)


def cleanup_remote_run(
    profile: RemoteProfileConfig,
    remote_rel: str,
    *,
    kill_processes: bool = True,
    remove_workspace: bool = True,
    timeout: int = 15,
) -> None:
    """Best-effort remote process termination and private workspace cleanup."""
    quoted_rel = shlex.quote(remote_rel)
    parts: list[str] = []
    if kill_processes:
        parts.append(
            f"if [ -f \"$HOME\"/{quoted_rel}/state/agent.pid ]; then "
            f"pid=$(cat \"$HOME\"/{quoted_rel}/state/agent.pid 2>/dev/null || true); "
            f"if [ -n \"$pid\" ]; then kill -TERM -\"$pid\" 2>/dev/null || kill -TERM \"$pid\" 2>/dev/null || true; "
            f"sleep 1; kill -KILL -\"$pid\" 2>/dev/null || kill -KILL \"$pid\" 2>/dev/null || true; fi; fi"
        )
    if remove_workspace:
        parts.append(f"rm -rf \"$HOME\"/{quoted_rel}")
    if not parts:
        return
    try:
        run_ssh_command(profile, " ; ".join(parts), timeout=timeout)
    except (ContractError, OSError, subprocess.SubprocessError):
        pass


def run_remote_validation(
    profile: RemoteProfileConfig,
    remote_rel: str,
    command: str,
    *,
    timeout: int = 60,
) -> dict[str, Any]:
    """Run one independent validation command inside the remote per-assignment workspace."""
    argv = shlex.split(command)
    if not argv or Path(argv[0]).name != argv[0]:
        raise ContractError("Validation executable must be a system command name")
    quoted_rel = shlex.quote(remote_rel)
    quoted_argv = " ".join(shlex.quote(a) for a in argv)
    remote_cmd = (
        f"cd \"$HOME\"/{quoted_rel}/workspace && "
        f"env PATH=/usr/bin:/bin HOME=\"$HOME\"/{quoted_rel}/state {quoted_argv}"
    )
    proc = run_ssh_command(profile, remote_cmd, timeout=timeout)
    return {"argv": argv, "exit_code": proc.returncode}
