"""Run the local OpenCode adapter and record a metadata-only receipt."""

import argparse
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid


DEFAULT_MODEL = "qwen2.5-coder:7b"
ENDPOINT = "http://127.0.0.1:11434"
PROVIDER = "rootedops-ollama"
SANDBOX = "/usr/bin/sandbox-exec"
PROFILE = """
(version 1)
(allow default)
(deny network*)
(allow network-bind (local ip "localhost:*"))
(allow network-inbound (local ip "localhost:*"))
(allow network-outbound (remote tcp "localhost:*"))
(deny file-read*)
(allow file-read* (subpath "/System") (subpath "/usr") (subpath "/bin")
 (subpath "/Library/Apple") (subpath "/private/var/db/dyld")
 (subpath "/dev") (literal "/private/etc/localtime")
 (subpath (param "RUN_DIRECTORY")) (literal (param "OPENCODE_BINARY")))
(deny process-exec)
(allow process-exec (literal (param "OPENCODE_BINARY")))
(deny file-write*)
(allow file-write* (subpath (param "RUN_DIRECTORY")) (literal "/dev/null"))
"""


class HandoffError(Exception):
    pass


def ollama_json(path, *, port=11434):
    # A direct socket ignores HTTP proxy settings and never follows redirects.
    if port not in (11434, 11435):
        raise HandoffError("Unapproved Ollama loopback port")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise HandoffError(f"Ollama {path} returned HTTP {response.status}")
        data = json.loads(response.read(2_000_000))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise HandoffError(f"Cannot verify Ollama {path} at loopback port {port}") from exc
    finally:
        connection.close()


def verify_model(model, *, port=11434):
    if (not re.fullmatch(r"[\w][\w./:-]*:[\w.-]+", model, re.ASCII)
            or model.lower().endswith("cloud")):
        raise HandoffError("Specify a tagged local Ollama model")
    query = ollama_json if port == 11434 else lambda path: ollama_json(path, port=port)
    policy = query("/api/status").get("cloud")
    if not isinstance(policy, dict) or policy.get("disabled") is not True:
        raise HandoffError("Ollama must explicitly report cloud inference disabled")
    models = query("/api/tags").get("models")
    if isinstance(models, list):
        for entry in models:
            if isinstance(entry, dict) and entry.get("name") == model:
                if not entry.get("remote_host") and not entry.get("remote_model"):
                    digest = entry.get("digest")
                    if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest):
                        return digest
    raise HandoffError("No matching local Ollama model with a verified listing digest")


def private_log_dir():
    path = Path.home() / "Library/Logs/rootedops"
    if any(part.is_symlink() for part in [path, *path.parents]):
        raise HandoffError("Symlink in receipt directory path")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise HandoffError("Receipt directory must be owned by you with mode 0700")
    return path


def open_receipt(directory, session):
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise HandoffError("Receipt directory must be owned by you with mode 0700")
        fd = os.open(f"{session}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     0o600, dir_fd=directory_fd)
        return os.fdopen(fd, "w", encoding="utf-8")
    finally:
        os.close(directory_fd)


def isolated_env(directory, model, context):
    config = {
        "enabled_providers": [PROVIDER],
        "model": f"{PROVIDER}/{model}",
        "small_model": f"{PROVIDER}/{model}",
        "share": "disabled",
        "permission": {"*": "deny"},
        "agent": {"handoff": {"mode": "primary", "permission": {"*": "deny"}}},
        "provider": {PROVIDER: {
            "npm": "@ai-sdk/openai-compatible",
            "name": "RootedOps Ollama",
            "options": {"baseURL": f"{ENDPOINT}/v1"},
            "models": {model: {
                "name": model, "limit": {"context": context, "output": min(4096, context // 4)},
            }},
        }},
    }
    return {
        "HOME": directory,
        "TMPDIR": directory,
        "XDG_CONFIG_HOME": f"{directory}/config",
        "XDG_DATA_HOME": f"{directory}/data",
        "XDG_CACHE_HOME": f"{directory}/cache",
        "XDG_STATE_HOME": f"{directory}/state",
        "PATH": "/usr/bin:/bin",
        "OPENCODE_CONFIG_CONTENT": json.dumps(config),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
    }


def sandbox_command(binary, directory, *arguments):
    if not os.access(SANDBOX, os.X_OK):
        raise HandoffError("macOS sandbox-exec is required")
    return [SANDBOX, "-D", f"OPENCODE_BINARY={binary}", "-D", f"RUN_DIRECTORY={directory}",
            "-p", PROFILE, binary, *arguments]


def verify_opencode(binary, directory, env):
    try:
        result = subprocess.run(sandbox_command(binary, directory, "--version"), cwd=directory,
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    except subprocess.TimeoutExpired as exc:
        raise HandoffError("OpenCode version probe timed out") from exc
    if result.returncode or result.stdout.strip() != b"opencode v2.4.4":
        raise HandoffError("OpenCode 2.4.4 must be runnable inside the macOS sandbox")


def execute(command, *, cwd, env, prompt, timeout):
    """Capture bounded stdout/stderr, including on deadline or interruption."""
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True) as process:
        buffers = [bytearray(), bytearray()]
        limits = [2_000_000, 256_000]
        truncated = [False, False]
        def drain(index, handle):
            while True:
                part = os.read(handle.fileno(), 65536)
                if not part: break
                buffers[index].extend(part)
                if len(buffers[index]) > limits[index]:
                    del buffers[index][:-limits[index]]
                    truncated[index] = True
        def feed():
            try:
                process.stdin.write(prompt)
                process.stdin.close()
            except (BrokenPipeError, OSError): pass
        threads = [threading.Thread(target=drain, args=(i, handle), daemon=True)
                   for i, handle in enumerate((process.stdout, process.stderr))]
        threads.append(threading.Thread(target=feed, daemon=True))
        for thread in threads: thread.start()
        failure = None
        try:
            process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            failure = exc
        finally:
            try: os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            process.wait()
            for thread in threads: thread.join(timeout=2)
        stdout, stderr = map(bytes, buffers)
        if isinstance(failure, subprocess.TimeoutExpired):
            raise subprocess.TimeoutExpired(command, timeout, output=stdout, stderr=stderr)
        if failure is not None: raise failure
        result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        result.stdout_truncated, result.stderr_truncated = truncated
        return result


def run_opencode(binary, model, context, prompt, timeout, receipt):
    with tempfile.TemporaryDirectory(prefix="rootedops-opencode-") as temp:
        directory = str(Path(temp).resolve())
        env = isolated_env(directory, model, context)
        verify_opencode(binary, directory, env)
        result = execute(
            sandbox_command(binary, directory, "run", "--standalone", "--format", "json",
                            "--agent", "handoff", "--model", f"{PROVIDER}/{model}"),
            cwd=directory, env=env, prompt=prompt.encode("utf-8"), timeout=timeout,
        )
    receipt["child_exit_code"] = result.returncode
    if result.returncode:
        return result.returncode if result.returncode > 0 else 128 - result.returncode, []
    return 0, verify_events(result.stdout, receipt)


def verify_events(output, receipt):
    messages = []
    session_ids = set()
    finished = False
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise HandoffError("OpenCode emitted invalid JSON events") from exc
        if not isinstance(event, dict):
            raise HandoffError("OpenCode emitted an invalid event")
        kind = event.get("type")
        if kind == "error":
            raise HandoffError("OpenCode reported an execution error")
        if kind == "tool_use":
            raise HandoffError("OpenCode reported an unauthorized tool request")
        session = event.get("sessionID")
        if isinstance(session, str) and session:
            session_ids.add(session)
        part = event.get("part")
        if not isinstance(part, dict):
            continue
        if kind == "step_finish":
            finished = part.get("reason") == "stop"
        if kind == "text" and isinstance(part.get("text"), str):
            messages.append(part["text"])
    if not finished or len(session_ids) != 1 or not any(text.strip() for text in messages):
        raise HandoffError("OpenCode did not report one completed text session")
    receipt["backend_session_id"] = session_ids.pop()
    return messages


def arguments():
    parser = argparse.ArgumentParser(description="Run OpenCode with local Ollama and stdin.")
    parser.add_argument("repo", help="repository name under the workspace, or - for the current directory")
    parser.add_argument("--workspace", type=Path,
                        default=os.environ.get("WORKSPACE") or Path.home() / "GitHub")
    parser.add_argument("--model", default=os.environ.get("OPENCODE_MODEL") or DEFAULT_MODEL)
    parser.add_argument("--context", type=int, default=16384, help="OpenCode context budget")
    parser.add_argument("--timeout", type=int, default=300, help="OpenCode run deadline in seconds")
    parser.add_argument("--prompt", help="supply text instead of reading stdin to EOF")
    args = parser.parse_args()
    if args.context < 4:
        parser.error("--context must be at least 4")
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    return args


def main():
    args = arguments()
    os.umask(0o077)
    session = str(uuid.uuid4())
    started = time.monotonic()
    receipt = {
        "schema_version": 1, "run_id": session, "adapter": "opencode-ollama",
        "provider": "ollama", "model": args.model, "context_budget": args.context,
        "started_at": datetime.now(timezone.utc).isoformat(), "child_exit_code": None,
        "timeout_seconds": args.timeout,
    }
    try:
        directory = private_log_dir()
        with open_receipt(directory, session) as log:
            status = 1
            messages = []
            try:
                workspace = args.workspace.expanduser().resolve()
                repo = Path.cwd() if args.repo == "-" else (workspace / args.repo).resolve()
                if args.repo != "-" and (Path(args.repo).name != args.repo
                                         or repo.parent != workspace):
                    raise HandoffError("Specify one repository name inside the workspace")
                if not repo.is_dir() or not (repo / ".git").exists():
                    raise HandoffError("Target must be a Git checkout")
                receipt["repository"] = str(repo)
                prompt = args.prompt if args.prompt is not None else sys.stdin.read()
                if not prompt.strip():
                    raise HandoffError("Supply a nonempty prompt via stdin or --prompt")
                binary = shutil.which("opencode")
                if binary is None:
                    raise HandoffError("OpenCode 2.4.4 is required on PATH")
                receipt["model_digest"] = verify_model(args.model)
                status, messages = run_opencode(str(Path(binary).resolve()), args.model,
                                                args.context, prompt, args.timeout, receipt)
                if status:
                    print(f"OpenCode failed with exit status {status}", file=sys.stderr)
            except HandoffError as exc:
                print(exc, file=sys.stderr)
            except subprocess.TimeoutExpired:
                status = 124
                print("OpenCode exceeded its execution deadline", file=sys.stderr)
            except (OSError, ValueError):
                print("Handoff could not read its input or run OpenCode", file=sys.stderr)
            except KeyboardInterrupt:
                status = 130
            receipt.update(exit_code=status, status="completed" if status == 0 else "failed",
                           duration_ms=round((time.monotonic() - started) * 1000))
            json.dump(receipt, log, indent=2)
            log.write("\n")
            log.flush()
            os.fsync(log.fileno())
        print(f"Receipt: {directory / (session + '.json')}", file=sys.stderr)
        for message in messages:
            print(message)
        return status
    except (OSError, HandoffError):
        print("Could not write a private execution receipt", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
