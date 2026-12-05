"""SSH-based remote execution transport, strict host verification, and scoped workspace sync."""

from dataclasses import dataclass
import io
import base64
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import signal
import threading
import shutil
import stat
import subprocess
import textwrap
import tarfile
from typing import Any, Optional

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
    stdout_limit: int = 2_000_000,
    stderr_limit: int = 256_000,
) -> subprocess.CompletedProcess[bytes]:
    """Run strict SSH with bounded capture independent of the local inference adapter."""
    cmd = [*build_ssh_base_command(profile), remote_command]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home())}
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 32_000_000
           for value in (stdout_limit, stderr_limit)):
        raise ValueError("SSH capture limits must be between 1 byte and 32 MB")
    with subprocess.Popen(cmd, cwd=str(Path.home()), env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as child:
        buffers = [bytearray(), bytearray()]
        limits = [stdout_limit, stderr_limit]
        truncated = [False, False]
        def drain(index, handle):
            while True:
                part = os.read(handle.fileno(), 65536)
                if not part:
                    break
                remaining = limits[index] - len(buffers[index])
                if remaining > 0:
                    buffers[index].extend(part[:remaining])
                if len(part) > remaining:
                    truncated[index] = True
        def feed():
            try:
                child.stdin.write(stdin_bytes)
                child.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        threads = [threading.Thread(target=drain, args=(i, handle), daemon=True)
                   for i, handle in enumerate((child.stdout, child.stderr))]
        threads.append(threading.Thread(target=feed, daemon=True))
        for thread in threads:
            thread.start()
        failure = None
        try:
            child.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            failure = exc
        finally:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
            for thread in threads:
                thread.join(timeout=2)
        stdout, stderr = map(bytes, buffers)
        if isinstance(failure, subprocess.TimeoutExpired):
            raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr)
        if failure is not None:
            raise failure
        result = subprocess.CompletedProcess(cmd, child.returncode, stdout, stderr)
        result.stdout_truncated, result.stderr_truncated = truncated
        return result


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



def probe_remote_bubblewrap(profile: RemoteProfileConfig, *, timeout: int = 20) -> None:
    """Require a real per-account isolated Bubblewrap probe before native execution."""
    command = (
        "/usr/bin/bwrap --unshare-all --die-with-parent --ro-bind / / "
        "--proc /proc --dev /dev --tmpfs /tmp /usr/bin/true"
    )
    proc = run_ssh_command(profile, command, timeout=timeout)
    if proc.returncode != 0:
        raise ContractError("Remote Bubblewrap account probe failed; native execution remains disabled")

def pack_directory_to_tar_bytes(directory: Path) -> bytes:
    """Serialize regular files and directories in directory into a safe tar archive."""
    buf = io.BytesIO()
    count = 0
    total = 0
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for path in sorted(directory.rglob("*")):
            count += 1
            if count > 10_000:
                raise ContractError("Workspace contains too many transfer entries")
            rel = path.relative_to(directory).as_posix()
            if path.is_symlink():
                raise ContractError(f"Refusing symlink in workspace transfer: {rel}")
            if path.is_dir():
                info = tarfile.TarInfo(name=rel)
                info.type = tarfile.DIRTYPE
                info.mode = 0o700
                tf.addfile(info)
            elif path.is_file():
                size = path.stat().st_size
                total += size
                if size < 0 or total > MAX_TAR_BYTES:
                    raise ContractError("Workspace transfer exceeds size limit")
                data = path.read_bytes()
                if len(data) != size:
                    raise ContractError("Workspace changed during transfer preparation")
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mode = 0o700 if (path.stat().st_mode & 0o100) else 0o600
                tf.addfile(info, io.BytesIO(data))
            if buf.tell() > MAX_TAR_BYTES:
                raise ContractError("Workspace transfer exceeds size limit")
    return buf.getvalue()


def unpack_tar_bytes_to_directory(tar_bytes: bytes, dest: Path) -> None:
    """Validate a complete bounded archive before extracting into an empty destination."""
    if len(tar_bytes) > MAX_TAR_BYTES:
        raise ContractError("Returned workspace archive exceeds size limit")
    dest = Path(dest)
    if dest.is_symlink():
        raise ContractError("Archive destination must not be a symlink")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any(dest.iterdir()):
        raise ContractError("Archive destination must be empty")
    dest_resolved = dest.resolve()
    seen: set[str] = set()
    selected: list[tuple[tarfile.TarInfo, str]] = []
    total = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as tf:
        members = tf.getmembers()
        if len(members) > 10_000:
            raise ContractError("Returned workspace archive has too many members")
        for member in members:
            raw_name = member.name
            while raw_name.startswith("./"):
                raw_name = raw_name[2:]
            if not raw_name or raw_name == ".":
                continue
            parts = PurePosixPath(raw_name).parts
            if "\\" in raw_name or raw_name.startswith("/") or ".." in parts:
                raise ContractError(f"Unsafe path in returned archive: {member.name}")
            if any(p in (".git", ".ssh", ".aws", ".codex") for p in parts):
                continue
            normalized = PurePosixPath(*parts).as_posix()
            if normalized in seen:
                raise ContractError(f"Duplicate archive member: {member.name}")
            seen.add(normalized)
            target = (dest_resolved / normalized).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ContractError(f"Path escape in returned archive: {member.name}")
            if not (member.isdir() or member.isfile()):
                raise ContractError(f"Refusing non-regular archive member: {member.name}")
            if member.isfile():
                total += member.size
                if member.size < 0 or total > MAX_TAR_BYTES:
                    raise ContractError("Returned workspace contents exceed size limit")
            selected.append((member, normalized))
        # No filesystem writes occur until every member passes validation.
        for member, relative in selected:
            target = dest_resolved / relative
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True, mode=0o700)
                continue
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            extracted = tf.extractfile(member)
            if extracted is None:
                raise ContractError(f"Archive member has no data: {member.name}")
            data = extracted.read(member.size + 1)
            if len(data) != member.size:
                raise ContractError(f"Incomplete archive member: {member.name}")
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            target.chmod(0o700 if (member.mode & 0o100) else 0o600)


def build_remote_supervisor(provider: str, remote_rel: str, args: list[str], timeout: int) -> str:
    """Construct a remote supervisor which owns the child session and durable logs."""
    if provider not in {"codex"}:
        raise ContractError("Remote Antigravity is fail-closed: per-run trust and sandbox controls are not documented")
    if isinstance(timeout, bool) or not 1 <= timeout <= 86_400:
        raise ContractError("Remote execution deadline is outside supported bounds")
    rel = remote_run_relpath(remote_rel.rsplit("/", 1)[-1])
    if remote_rel != rel:
        raise ContractError("Remote supervisor path is outside the managed run root")
    payload = base64.b64encode(json.dumps({"args": args}).encode()).decode("ascii")
    runner = textwrap.dedent("""\
        import base64,json,os,signal,subprocess,sys,time
        home=os.environ['HOME']; rel=sys.argv[1]; timeout=int(sys.argv[2]); state=os.path.join(home,rel,'state'); work=os.path.join(home,rel,'workspace')
        os.makedirs(state,mode=0o700,exist_ok=True)
        data=json.loads(base64.b64decode(sys.argv[3])); args=data['args']; args=[os.path.join(home,'.local/bin/codex') if a=='__CODEX_BIN__' else (work if a=='__WORKDIR__' else a) for a in args]
        flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0)
        out=os.fdopen(os.open(os.path.join(state,'stdout.ndjson'),flags,0o600),'wb',buffering=0)
        err=os.fdopen(os.open(os.path.join(state,'stderr.log'),flags,0o600),'wb',buffering=0)
        child=subprocess.Popen(args,cwd=work,env={'HOME':home,'PATH':os.path.join(home,'.local/bin')+':/usr/bin:/bin','TMPDIR':state},stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        cancelled=[False]
        def cancel(signum,frame):
            cancelled[0]=True
            try: os.killpg(child.pid,signal.SIGTERM)
            except ProcessLookupError: pass
        for sig in (signal.SIGHUP,signal.SIGINT,signal.SIGTERM): signal.signal(sig,cancel)
        try: child.stdin.write(sys.stdin.buffer.read())
        except BrokenPipeError: pass
        finally: child.stdin.close()
        deadline=time.monotonic()+timeout
        import threading
        overflow=[False]
        def copy(src,dst,forward):
            total=0
            while True:
                b=src.read(65536)
                if not b: break
                total+=len(b)
                if total>2_000_000:
                    overflow[0]=True; cancel(signal.SIGTERM,None); break
                dst.write(b)
                if forward:
                    try: sys.stdout.buffer.write(b); sys.stdout.buffer.flush()
                    except (BrokenPipeError,OSError): cancel(signal.SIGTERM,None); break
        ts=[threading.Thread(target=copy,args=(child.stdout,out,True)),threading.Thread(target=copy,args=(child.stderr,err,False))]
        for t in ts:t.start()
        while child.poll() is None and not cancelled[0] and time.monotonic()<deadline: time.sleep(.1)
        timed_out=child.poll() is None and not cancelled[0]
        if child.poll() is None:
            if not cancelled[0]: cancel(signal.SIGTERM,None)
            time.sleep(2)
            try: os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            child.wait(); code=124 if timed_out else (125 if overflow[0] else 130)
        else: code=125 if overflow[0] else (130 if cancelled[0] else child.returncode)
        for t in ts:t.join()
        report={'exit_code':code,'timed_out':timed_out,'cancelled':cancelled[0],
                'output_limit_exceeded':overflow[0],'stdout_limit_bytes':2000000,
                'stderr_limit_bytes':2000000,'finished_at':time.time()}
        tmp=os.path.join(state,'.supervisor.json.tmp'); final=os.path.join(state,'supervisor.json')
        fd=os.open(tmp,flags,0o600)
        with os.fdopen(fd,'w') as f: json.dump(report,f); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,final)
        sys.exit(code)
    """)
    encoded_runner = base64.b64encode(runner.encode()).decode("ascii")
    code = "import base64;exec(compile(base64.b64decode(\'" + encoded_runner + "\'),\'remote-supervisor\',\'exec\'))"
    return "python3 -c " + shlex.quote(code) + " " + shlex.quote(rel) + " " + str(timeout) + " " + shlex.quote(payload)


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
    proc = run_ssh_command(profile, cmd, timeout=timeout, stdout_limit=MAX_TAR_BYTES + 1)
    if proc.returncode != 0:
        raise ContractError(f"Failed to retrieve remote workspace (exit {proc.returncode})")
    if getattr(proc, "stdout_truncated", False):
        raise ContractError("Returned workspace archive was truncated; remote workspace retained")
    unpack_tar_bytes_to_directory(proc.stdout, local_dest)



def retrieve_remote_logs(profile: RemoteProfileConfig, remote_rel: str, local_dest: Path, *, timeout: int = 30) -> None:
    """Recover bounded supervisor logs without deleting the remote run."""
    quoted_rel = shlex.quote(remote_rel)
    cmd = f"tar -cf - -C \"$HOME\"/{quoted_rel}/state stdout.ndjson stderr.log supervisor.json 2>/dev/null"
    proc = run_ssh_command(profile, cmd, timeout=timeout, stdout_limit=4_100_000)
    if proc.returncode != 0 or getattr(proc, "stdout_truncated", False):
        raise ContractError("Failed to retrieve remote supervisor logs; remote run retained")
    unpack_tar_bytes_to_directory(proc.stdout, local_dest)

def cleanup_remote_run(
    profile: RemoteProfileConfig,
    remote_rel: str,
    *,
    kill_processes: bool = True,
    remove_workspace: bool = True,
    timeout: int = 15,
) -> None:
    """Refuse cleanup by default so operator evidence remains recoverable."""
    raise ContractError("Remote run cleanup is disabled; preserve artifacts for explicit operator reconciliation")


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
        f"command -v bwrap >/dev/null && bwrap --die-with-parent --unshare-user --unshare-pid --unshare-net "
        f"--ro-bind / / --dir /work --dev /dev --proc /proc --tmpfs /tmp --tmpfs /home --tmpfs /root "
        f"--bind \"$HOME\"/{quoted_rel}/workspace /work --chdir /work "
        f"--setenv HOME /tmp --setenv PATH /usr/bin:/bin -- {quoted_argv}"
    )
    proc = run_ssh_command(profile, remote_cmd, timeout=timeout)
    return {"argv": argv, "exit_code": proc.returncode}

