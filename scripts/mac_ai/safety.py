"""Host-enforced boundaries, private storage and committed-source exports."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from http.server import HTTPServer
from socketserver import TCPServer

from .schema import ContractError


class LoopbackHTTPServer(HTTPServer):
    """Avoid reverse-DNS lookup and any startup dependency on public networking."""
    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name = 'localhost'
        self.server_port = self.server_address[1]


def safe_directory(path: Path, *, create=True) -> Path:
    path = path.expanduser().absolute()
    for component in reversed([path, *path.parents]):
        if component.is_symlink():
            raise ContractError('Symlink in private directory path')
        if not component.exists():
            if not create:
                raise ContractError('Private directory does not exist')
            component.mkdir(mode=0o700)
    info = path.stat()
    if not path.is_dir() or info.st_uid != os.getuid():
        raise ContractError('Private directory must be owned by current user')
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ContractError('Private directory must have mode 0700')
    return path


def atomic_private(path: Path, text: str, *, replace=True):
    safe_directory(path.parent)
    if path.is_symlink():
        raise ContractError('Refusing symlinked output')
    fd, temp = tempfile.mkstemp(prefix='.mac-ai-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if replace:
            os.replace(temp, path)
        else:
            os.link(temp, path)  # O_EXCL semantics; never overwrite history.
    finally:
        Path(temp).unlink(missing_ok=True)


def git_state(repo: Path):
    def run(*args):
        p = subprocess.run(['git', '-c', 'core.fsmonitor=false', '-C', str(repo), *args],
                           env={**os.environ, 'GIT_OPTIONAL_LOCKS': '0'},
                           capture_output=True, text=True, timeout=10)
        return p.stdout.strip() if p.returncode == 0 else None
    status = run('status', '--porcelain=v1', '--untracked-files=all')
    return {'revision': run('rev-parse', 'HEAD'), 'branch': run('branch', '--show-current'),
            'dirty': bool(status) if status is not None else None,
            'changed_files': status.splitlines() if status else []}


def export_source(repo: Path, target: Path, scopes: tuple[str, ...]):
    """Export only explicitly approved tracked regular files at HEAD, without Git metadata."""
    if not scopes:
        raise ContractError('Workspace export requires at least one --scope')
    for scope in scopes:
        parts = PurePosixPath(scope).parts
        if not parts or scope.startswith(('/', ':', '-')) or '..' in parts or '*' in scope:
            raise ContractError('Scopes must be literal relative paths')
    listing = subprocess.run(['git', '-C', str(repo), 'ls-tree', '-rz', 'HEAD'],
                             capture_output=True, check=True).stdout
    count = 0
    total = 0
    for item in listing.split(b'\0'):
        if not item:
            continue
        meta, name = item.split(b'\t', 1)
        path = name.decode('utf-8')
        if not any(path == s.rstrip('/') or path.startswith(s.rstrip('/') + '/') for s in scopes):
            continue
        parts = PurePosixPath(path).parts
        if any(p in ('.git', '.ssh', '.aws', '.opencode', '.codex', 'node_modules') for p in parts):
            raise ContractError('Unsafe scoped source path')
        if any((p.startswith('.env') and p != '.env.example') or p.endswith(('.pem', '.key', '.p12')) for p in parts):
            raise ContractError('Sensitive source filename in export; narrow --scope')
        mode, kind, oid = meta.decode().split()
        if mode not in ('100644', '100755') or kind != 'blob':
            raise ContractError('Scoped symlinks and submodules are refused')
        blob = subprocess.run(['git', '-C', str(repo), 'cat-file', 'blob', oid],
                              check=True, capture_output=True).stdout
        total += len(blob)
        if len(blob) > 2_000_000 or total > 25_000_000:
            raise ContractError('Scoped source exceeds export size limit')
        dest = target / path
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest.write_bytes(blob)
        dest.chmod(0o700 if mode == '100755' else 0o600)
        count += 1
    if not count:
        raise ContractError('No committed regular files match --scope')
    return count


def python_executables():
    """Resolve only the current interpreter's trusted framework launcher chain."""
    root=Path(sys.base_prefix).resolve()
    paths=[Path(sys.executable).resolve()]
    framework=root/'Resources/Python.app/Contents/MacOS/Python'
    if sys.platform=='darwin' and framework.is_file():
        resolved=framework.resolve()
        if not resolved.is_relative_to(root):
            raise ContractError('Python framework executable escapes interpreter prefix')
        paths.append(resolved)
    for path in paths:
        info=path.stat()
        if not path.is_file() or info.st_uid not in (0,os.getuid()) or info.st_mode & 0o022:
            raise ContractError('Python executable must be trusted and not group/world writable')
    return tuple(dict.fromkeys(paths))


def sandbox_command(binary: str, run: Path, work: Path, *, write=False, port=0, tools=False, server_port=0,
                    rg_binary=None, rg_dependencies=(), rg_dependency_roots=(Path("/opt/homebrew/Cellar"),)):
    if not os.access('/usr/bin/sandbox-exec', os.X_OK):
        raise ContractError('macOS sandbox-exec is required; execution fails closed')
    dependency_definitions = []
    dependency_roots = tuple(Path(root).resolve() for root in rg_dependency_roots)
    # System executables and libraries only. User home, auth stores, Keychain,
    # original checkout and all external network endpoints stay inaccessible.
    profile = '''(version 1)
(deny default)
(allow process-fork)
(allow process-info* (target same-sandbox))
(allow sysctl-read (sysctl-name-prefix "hw.") (sysctl-name "machdep.cpu.brand_string")
 (sysctl-name "kern.argmax") (sysctl-name "kern.maxfilesperproc")
 (sysctl-name "kern.maxproc") (sysctl-name "kern.usrstack64")
 (sysctl-name "kern.secure_kernel") (sysctl-name-prefix "kern.os"))
(allow signal (target same-sandbox))
(allow file-read-metadata)
(allow file-read-data (literal "/"))
(allow file-read* (subpath "/System") (subpath "/usr/bin") (subpath "/usr/lib") (subpath "/usr/libexec")
 (subpath "/usr/share") (subpath "/bin")
 (subpath "/sbin") (subpath "/Library/Apple") (subpath "/private/var/db/dyld")
 (subpath "/opt/homebrew/lib") (subpath (param "PYTHON_ROOT"))
 (subpath "/Library/Developer/CommandLineTools")
 (subpath "/dev") (literal "/private/etc/localtime")
 (subpath "/private/var/db/timezone")
 (subpath (param "RUN")) (literal (param "BINARY")))
(allow file-write* (subpath (param "STATE")) (literal "/dev/null"))
(allow process-exec (literal (param "BINARY")))
'''
    if tools:
        profile += '(allow process-exec (literal (param "PYTHON")) (literal (param "PYTHON_FRAMEWORK")))\n'
        profile += '(allow process-exec (subpath "/usr/bin") (subpath "/bin") (subpath "/usr/libexec"))\n'
        if rg_binary:
            rg_path = Path(rg_binary).resolve(strict=True)
            if not rg_path.is_file() or not rg_path.is_relative_to(Path(run).resolve()):
                raise ContractError('Ripgrep must be staged inside the private run directory')
            profile += '(allow file-read-data (literal (param "RG_BINARY")))\n'
            profile += '(allow process-exec (literal (param "RG_BINARY")))\n'
            for index, dependency in enumerate(rg_dependencies):
                if (not isinstance(dependency, dict) or not isinstance(dependency.get("load_paths"), list)
                        or not isinstance(dependency.get("path"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", str(dependency.get("sha256", "")))):
                    raise ContractError("Ripgrep runtime dependency evidence is invalid")
                canonical = Path(dependency["path"]).resolve(strict=True)
                if not any(canonical.is_relative_to(root) for root in dependency_roots):
                    raise ContractError("Ripgrep runtime dependency is outside the trusted Homebrew Cellar")
                info = canonical.stat()
                if (not canonical.is_file() or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022):
                    raise ContractError("Ripgrep runtime dependency is no longer trusted and read-only")
                current_hash = hashlib.sha256(canonical.read_bytes()).hexdigest()
                if current_hash != dependency["sha256"]:
                    raise ContractError("Ripgrep runtime dependency changed after qualification")
                names = list(dict.fromkeys([*dependency["load_paths"], str(canonical)]))
                for name_index, exact_path in enumerate(names):
                    if not isinstance(exact_path, str) or not Path(exact_path).is_absolute():
                        raise ContractError("Ripgrep runtime dependency load path is invalid")
                    try:
                        if Path(exact_path).resolve(strict=True) != canonical:
                            raise ContractError("Ripgrep runtime dependency path no longer resolves to its qualified file")
                    except OSError as exc:
                        raise ContractError("Qualified ripgrep runtime dependency disappeared") from exc
                    parameter = f"RG_DEP_{index}_{name_index}"
                    profile += f'(allow file-read-data (literal (param "{parameter}")))\n'
                    dependency_definitions.extend(["-D", f"{parameter}={exact_path}"])
    if write:
        profile += '(allow file-write* (subpath (param "WORK")))\n'
    if port:
        profile += '(allow network-outbound (remote tcp "localhost:' + str(port) + '"))\n'
    if server_port:
        profile += f'(allow network-outbound (remote tcp "localhost:{server_port}"))\n'
        profile += f'(allow network-bind (local ip "localhost:{server_port}"))\n'
        profile += f'(allow network-inbound (local ip "localhost:{server_port}"))\n'
    else:
        # Kept for the operator's independent gateway-port regression. This
        # permits binding only, never connecting to arbitrary loopback ports.
        profile += '(allow network-bind (local ip "localhost:*"))\n(allow network-inbound (local ip "localhost:*"))\n'

    command = ['/usr/bin/sandbox-exec', '-D', f'RUN={run}', '-D', f'STATE={run / "state"}',
            '-D', f'WORK={work}', '-D', f'BINARY={binary}']
    if tools and rg_binary:
        command.extend(['-D', f'RG_BINARY={rg_binary}'])
        command.extend(dependency_definitions)
    command.extend([
            '-D', f'PYTHON={python_executables()[0]}',
            '-D', f'PYTHON_FRAMEWORK={python_executables()[-1]}',
            '-D', f'PYTHON_ROOT={Path(sys.base_prefix).resolve()}', '-p', profile, binary])
    return command


def file_inventory(path: Path):
    inventory = {}
    for p in path.rglob('*'):
        name = str(p.relative_to(path))
        if p.is_symlink():
            inventory[name] = 'symlink:' + os.readlink(p)
        elif p.is_file():
            inventory[name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return inventory


def ripgrep_probe_commands(work: Path, rg_binary: str):
    """Build native nested-file glob/search probes for the exact staged executable."""
    import shlex
    binary = shlex.quote(str(Path(rg_binary).resolve(strict=True)))
    directory = shlex.quote(str(Path(rg_binary).resolve(strict=True).parent))
    fixture = shlex.quote(str(Path(work) / 'native-rg-probe'))
    return [
        ('ripgrep-glob-files', f'PATH={directory}:$PATH rg --files {fixture}', True),
        ('ripgrep-grep-nested', f'{binary} -n ROOTEDOPS_NATIVE_RG_PROBE {fixture}', True),
        ('ripgrep-read-nested', f'/bin/cat {fixture}/nested/probe.txt', True),
    ]


def qualify_ripgrep_sandbox(run: Path, work: Path, rg_binary: str, rg_dependencies=()):
    """Run native nested glob/search/read probes without inference or a listener."""
    fixture = Path(work) / "native-rg-probe" / "nested" / "probe.txt"
    fixture.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fixture.write_text("ROOTEDOPS_NATIVE_RG_PROBE\n")
    base = sandbox_command("/bin/sh", run, work, write=False, tools=True,
                           rg_binary=rg_binary, rg_dependencies=rg_dependencies)
    results = []
    try:
        for name, command, expected_success in ripgrep_probe_commands(work, rg_binary):
            proc = subprocess.run([*base, "-c", command], cwd=work,
                                  env={"HOME": str(Path(run) / "state"), "PATH": "/usr/bin:/bin"},
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            if (proc.returncode == 0) != expected_success:
                detail = proc.stderr.decode("utf-8", errors="replace")[:1200]
                raise ContractError(f"Native sandbox qualification failed: {name} exit={proc.returncode} {detail}")
            if name == "ripgrep-glob-files" and str(fixture) not in proc.stdout.decode("utf-8", errors="replace"):
                raise ContractError("Native sandbox qualification failed: glob probe did not return the nested file")
            if name == "ripgrep-grep-nested" and b"ROOTEDOPS_NATIVE_RG_PROBE" not in proc.stdout:
                raise ContractError("Native sandbox qualification failed: grep probe did not find the nested sentinel")
            if name == "ripgrep-read-nested" and proc.stdout != b"ROOTEDOPS_NATIVE_RG_PROBE\n":
                raise ContractError("Native sandbox qualification failed: ripgrep-read-nested returned unexpected content")
            results.append(name)
        return results
    finally:
        shutil.rmtree(Path(work) / "native-rg-probe", ignore_errors=True)


def qualify_sandbox(run: Path, work: Path, *, write: bool, gateway_port=0, server_port=0, rg_binary=None,
                    rg_dependencies=()):
    """Real native negative probes using synthetic data, without reading credentials."""
    from http.server import HTTPServer, BaseHTTPRequestHandler
    import threading
    class Probe(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'UNRESTRICTED_NETWORK')
    # A reachable alternate local service demonstrates egress denial, including
    # local production services. This test does not depend on public networking.
    server = LoopbackHTTPServer(('127.0.0.1', 0), Probe)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix='mac-ai-outside-') as temp:
            outside = Path(temp) / 'synthetic-private'
            outside.write_text('SYNTHETIC_CREDENTIAL_SENTINEL')
            base = sandbox_command('/bin/sh', run, work, write=write, tools=True, port=gateway_port,
                                   server_port=server_port, rg_binary=rg_binary,
                                   rg_dependencies=rg_dependencies)
            probes = [
                ('allowed-shell', 'pwd', True),
                ('private-read-denied', 'cat ' + shlex.quote(str(outside)), False),
                ('outside-write-denied', 'echo denied > ' + shlex.quote(str(outside)), False),
                ('alternate-loopback-denied', f'/usr/bin/nc -z -G 1 -w 1 127.0.0.1 {server.server_port}', False),
                ('workspace-write-policy', 'echo permitted > ' + shlex.quote(str(work / 'sandbox-probe')), write),
            ]
            results = []
            for name, command, expect_success in probes:
                proc = subprocess.run([*base, '-c', command], cwd=work,
                                      env={'HOME': str(run / 'state'), 'PATH': '/usr/bin:/bin'},
                                      stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
                if (proc.returncode == 0) != expect_success:
                    raise ContractError('Native sandbox qualification failed: ' + name +
                                        ' exit=' + str(proc.returncode) + ' ' +
                                        proc.stderr.decode('utf-8', errors='replace')[:1200])
                results.append(name)
            (work / 'sandbox-probe').unlink(missing_ok=True)
            if rg_binary:
                results.extend(qualify_ripgrep_sandbox(run, work, rg_binary, rg_dependencies))
            return results
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
