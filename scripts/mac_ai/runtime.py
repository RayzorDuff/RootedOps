"""Qualified private OpenCode server/client lifecycle and bounded private evidence."""
import base64
from contextlib import contextmanager
import http.client
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import signal
import shutil
import socket
import subprocess
import sys
import threading
import time

import ollama_handoff
from .schema import ContractError
from .safety import atomic_private, sandbox_command

STRUCTURED_ERROR_CATEGORIES = {
    "context_limit_exceeded": "context_limit_exceeded",
    "output_limit_exceeded": "output_limit_exceeded",
    "request_too_large": "request_too_large",
    "provider_rate_limited": "provider-rate-limit",
    "rate_limit_exceeded": "provider-rate-limit",
    "quota_exhausted": "upstream-allowance-exhausted",
    "insufficient_quota": "upstream-allowance-exhausted",
    "provider_authentication_required": "provider-authentication",
}


def structured_error_category(stdout=b"", stderr=b""):
    """Return a category only for known structured gateway/provider error codes."""
    for stream in (stdout, stderr):
        raw = stream if isinstance(stream, bytes) else str(stream).encode("utf-8", errors="replace")
        for line in raw[-256_000:].splitlines():
            try:
                value = json.loads(line)
            except (ValueError, TypeError):
                continue
            pending = [(value, 0)]
            while pending:
                item, depth = pending.pop()
                if depth > 6:
                    continue
                if isinstance(item, dict):
                    code = item.get("code") or item.get("error_code")
                    kind = item.get("type") or item.get("error_type")
                    if isinstance(code, str) and (kind == "rootedops_local_gateway" or code in STRUCTURED_ERROR_CATEGORIES):
                        mapped = STRUCTURED_ERROR_CATEGORIES.get(code)
                        if mapped:
                            return mapped
                    for key in ("error", "data", "response", "body", "details", "cause"):
                        if key in item:
                            child = item[key]
                            if isinstance(child, str) and child.lstrip().startswith(("{", "[")):
                                try:
                                    child = json.loads(child)
                                except ValueError:
                                    continue
                            pending.append((child, depth + 1))
                elif isinstance(item, list):
                    pending.extend((child, depth + 1) for child in item[:32])
    return None


def macho_runtime_dependencies(binary, *, runner=subprocess.run, trusted_roots=(Path("/opt/homebrew/Cellar"),), max_dependencies=32):
    """Return a verified exact-path dependency closure for the staged Mach-O.

    System libraries are already readable through the base profile. Non-system
    dependencies are allowed only from the canonical Homebrew Cellar tree and
    are returned as exact load and resolved paths with content digests. Unknown,
    missing, mutable, or unresolved dependencies fail closed.
    """
    if sys.platform != "darwin":
        return []
    roots = tuple(Path(root).resolve() for root in trusted_roots)
    pending = [Path(binary).resolve(strict=True)]
    visited: set[Path] = set()
    records: dict[Path, dict] = {}
    while pending:
        image = pending.pop()
        if image in visited:
            continue
        visited.add(image)
        try:
            result = runner(["/usr/bin/otool", "-L", str(image)], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ContractError("Ripgrep runtime dependency inspection failed") from exc
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        if result.returncode:
            raise ContractError("Ripgrep runtime dependency inspection failed")
        for line in output.splitlines()[1:]:
            match = re.match(r"^\s+(.+?) \(compatibility version [^)]+\)$", line)
            if not match:
                if line.strip():
                    raise ContractError("Ripgrep has an unrecognized Mach-O dependency entry")
                continue
            load_path = match.group(1)
            if load_path.startswith(("/System/Library/", "/usr/lib/")):
                continue
            if not load_path.startswith("/"):
                raise ContractError("Ripgrep has an unresolved non-absolute runtime dependency")
            requested = Path(load_path)
            try:
                resolved = requested.resolve(strict=True)
            except OSError as exc:
                raise ContractError(f"Ripgrep runtime dependency is missing: {load_path}") from exc
            if not any(resolved.is_relative_to(root) for root in roots):
                raise ContractError("Ripgrep runtime dependency is outside the trusted Homebrew Cellar")
            info = resolved.stat()
            if (not resolved.is_file() or info.st_size < 1 or info.st_size > 128_000_000
                    or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022):
                raise ContractError("Ripgrep runtime dependency is not a trusted read-only regular file")
            digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
            entry = records.setdefault(resolved, {"load_paths": [], "path": str(resolved), "sha256": digest})
            if entry["sha256"] != digest:
                raise ContractError("Ripgrep runtime dependency changed during qualification")
            if load_path not in entry["load_paths"]:
                entry["load_paths"].append(load_path)
            pending.append(resolved)
            if len(records) > max_dependencies:
                raise ContractError("Ripgrep runtime dependency closure exceeds the bounded limit")
    return [records[path] for path in sorted(records, key=str)]


def stage_ripgrep(run, *, runner=subprocess.run, which=shutil.which, dependency_resolver=macho_runtime_dependencies):
    """Copy a trusted host ripgrep into the private run and pin its bytes for that run."""
    source_name = which("rg")
    if not source_name:
        raise ContractError("A host ripgrep executable is required for sandboxed OpenCode glob/grep tools")
    try:
        source = Path(source_name).resolve(strict=True)
    except OSError as exc:
        raise ContractError("Ripgrep executable disappeared before runtime staging") from exc
    info = source.stat()
    if (not source.is_file() or info.st_size < 1 or info.st_size > 64_000_000
            or info.st_uid not in (0, os.getuid())
            or info.st_mode & 0o022):
        raise ContractError("Ripgrep must be a trusted, non-group/world-writable executable")
    destination_dir = Path(run) / "runtime" / "tool-bin"
    destination_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = destination_dir / "rg"
    if destination.exists() or destination.is_symlink():
        raise ContractError("Private ripgrep destination already exists")
    data = source.read_bytes()
    if not data or len(data) > 64_000_000:
        raise ContractError("Ripgrep executable exceeds the staging limit")
    destination.write_bytes(data)
    destination.chmod(0o700)
    digest = hashlib.sha256(data).hexdigest()
    copied_digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    if digest != copied_digest:
        raise ContractError("Staged ripgrep digest verification failed")
    try:
        version = runner([str(destination), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                         timeout=5, check=False, env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError) as exc:
        raise ContractError("Ripgrep version qualification failed") from exc
    first_line = (version.stdout or b"").decode("utf-8", errors="replace").splitlines()
    if version.returncode != 0 or not first_line or not re.fullmatch(r"ripgrep [0-9]+\.[0-9]+\.[0-9]+", first_line[0]):
        raise ContractError("Ripgrep version qualification failed")
    dependencies = dependency_resolver(destination, runner=runner)
    return {"path": str(destination), "version": first_line[0], "sha256": digest,
            "dependencies": dependencies}


class RuntimeFailure(ContractError):
    def __init__(self, category, remediation, exit_code=None):
        self.category, self.remediation, self.exit_code = category, remediation, exit_code
        super().__init__(category + ': ' + remediation)


def category(stdout=b'', stderr=b'', stage='execution'):
    structured = structured_error_category(stdout, stderr)
    if structured:
        return structured
    data=(stdout+b'\n'+stderr).decode('utf-8',errors='replace').lower()
    # Only fixed categories leave the private diagnostic store. Error text is
    # untrusted and can contain prompts, headers, source or provider credentials.
    if 'sandbox-exec:' in data: return 'sandbox-compilation'
    if 'bun has crashed' in data or 'panic(main thread)' in data: return 'server-runtime-crash'
    if 'reporting readiness' in data: return 'server-startup'
    if 'model unavailable' in data or 'provider.no-route' in data: return 'configuration'
    if 'configuration' in data or 'configerror' in data or 'invalid config' in data: return 'configuration'
    if '429' in data or 'rate limit' in data: return 'provider-rate-limit'
    if 'provider http 402' in data or 'allowance' in data or 'quota' in data or 'insufficient_quota' in data: return 'upstream-allowance-exhausted'
    if 'budget exhausted' in data: return 'budget-exhaustion'
    if '401' in data or 'unauthorized' in data: return 'provider-authentication'
    if '403' in data or 'forbidden' in data: return 'provider-access'
    if 'unapproved model' in data or 'provider http 400' in data or 'provider http 404' in data or 'provider http 422' in data: return 'model-incompatibility'
    if 'schema verification failed' in data or 'econnrefused' in data or 'could not reach server' in data: return 'provider-transport'
    if 'tool' in data and ('error' in data or 'denied' in data): return 'tool-execution'
    return stage


def private_diagnostics(run, name, result, *, sensitive=()):
    text=(b'STDOUT\n'+(result.stdout or b'')+b'\nSTDERR\n'+(result.stderr or b'')).decode('utf-8',errors='replace')
    for value in sensitive:
        if value: text=text.replace(value,'[redacted]')
    text=re.sub(r'(?i)(bearer|basic)\s+[^\s"\\]+',r'\1 [redacted]',text)
    text=re.sub(r'(?i)((?:api[_-]?key|authorization|password)\s*[=:]\s*)[^\s,}]+',r'\1[redacted]',text)
    path=run/(name+'.private.txt')
    atomic_private(path,text[-512000:])
    return str(path)


def stop_process(process):
    if process.poll() is None:
        # Give OpenCode's teardown handler time to kill its separately grouped tools.
        process.terminate()
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: pass
    try: os.killpg(process.pid,signal.SIGKILL)
    except ProcessLookupError: pass
    process.wait(timeout=5)


class Capture:
    def __init__(self, process):
        self.stdout=bytearray();self.stderr=bytearray();self.lines=queue.Queue();self.threads=[]
        def read(handle, dest, ready=False):
            pending=b''
            while True:
                part=os.read(handle.fileno(),4096)
                if not part: break
                dest.extend(part)
                if len(dest)>256000: del dest[:-256000]
                if ready:
                    pending+=part
                    while b'\n' in pending:
                        line,pending=pending.split(b'\n',1);self.lines.put(line[:4096])
            if ready:self.lines.put(None)
        for handle,dest,ready in ((process.stdout,self.stdout,True),(process.stderr,self.stderr,False)):
            thread=threading.Thread(target=read,args=(handle,dest,ready),daemon=True);thread.start();self.threads.append(thread)
    def result(self, code):
        for thread in self.threads: thread.join(timeout=2)
        return subprocess.CompletedProcess([],code,bytes(self.stdout),bytes(self.stderr))


def unused_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));return sock.getsockname()[1]


@contextmanager
def private_server(binary,run,work,env,*,gateway_port,tools,write,deadline,sensitive=(),rg_binary=None,
                   rg_dependencies=()):
    port=unused_port();password=secrets.token_hex(32)
    server_env={**env,'OPENCODE_PASSWORD':password,'OPENCODE_PRINT_LOGS':'1'}
    base=sandbox_command(binary,run,work,write=write,port=gateway_port,tools=tools,
                         server_port=port,rg_binary=rg_binary,rg_dependencies=rg_dependencies)
    command=[*base,'serve','--stdio','--hostname','127.0.0.1','--port',str(port)]
    process=subprocess.Popen(command,cwd=work,env=server_env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE,start_new_session=True)
    capture=Capture(process);ready=False
    try:
        startup_deadline=min(deadline,time.monotonic()+30)
        while time.monotonic()<startup_deadline:
            try: line=capture.lines.get(timeout=min(1,max(.01,deadline-time.monotonic())))
            except queue.Empty:
                if process.poll() is not None: break
                continue
            if line is None:break
            try: info=json.loads(line)
            except ValueError: continue
            if info.get('url')!=f'http://127.0.0.1:{port}':
                raise RuntimeFailure('readiness-ipc','The private server advertised an unexpected endpoint.')
            ready=True;break
        if not ready:
            result=capture.result(process.poll())
            raise RuntimeFailure(category(result.stdout,result.stderr,'server-startup'),
                                  'Inspect the bounded private server diagnostics; no inference was dispatched.',process.poll())
        # The native CLI authenticates its documented V2 server.info request.
        client_env={**env,'OPENCODE_PASSWORD':password,'OPENCODE_PRINT_LOGS':'1'}
        yield base,client_env,f'http://127.0.0.1:{port}',port
    finally:
        if process.stdin:process.stdin.close() # official --stdio ownership lease
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: stop_process(process)
        result=capture.result(process.returncode)
        private_diagnostics(run,'server',result,sensitive=(password,*sensitive))
        for handle in (process.stdout,process.stderr):handle.close()
