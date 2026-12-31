#!/usr/bin/env python3
"""Omnigent host service with the RootedOps managed GitHub environment (#317).

Run it with the Omnigent virtualenv's Python in place of
``omnigent.host.service_entry``. Every harness (Claude, Codex, Antigravity,
OpenCode) and all of its subprocesses descend from a per-session runner, so the
environment is set once, where the host builds the runner's environment. Runners
for unmanaged workspaces are unchanged.

This wraps a private Omnigent function. It refuses to start on a version it was
not tested with, rather than run managed sessions with personal credentials.
"""
import importlib.util
import inspect
import os
from pathlib import Path
import re
import subprocess
import sys

SUPPORTED = ("0.24.0",)
PASSTHROUGH = "OMNIGENT_RUNNER_ENV_PASSTHROUGH"


def _client():
    spec = importlib.util.spec_from_file_location("omnigent_github_client",
                                                  Path(__file__).resolve().parent / "omnigent_github_client.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def runner_environment(client, env, workspace):
    """The runner environment for one session workspace."""
    if not workspace:  # host-level probes have none; "" would mean the daemon's own directory
        return env
    workspace = os.path.realpath(workspace)
    if not client.is_managed(workspace, {}):
        return env
    key = re.sub(r"[^A-Za-z0-9]+", "-", workspace).strip("-")[-120:]
    state = Path(env.get("HOME") or Path.home()) / ".cache/rootedops-github" / key
    managed = client.managed_environment(workspace, env, state)
    managed[client.WORKSPACE_ENV] = workspace
    # Codex and OpenCode filter their subprocess environment; name what must survive.
    names = [n for n in env.get(PASSTHROUGH, "").split(",") if n and n not in client.STRIP]
    names += [*client.MANAGED_KEYS, "OMNIGENT_RUNNER_PRIMARY_SESSION_ID"]
    managed[PASSTHROUGH] = ",".join(dict.fromkeys(names))
    return managed


def managed_clone(client, frame, result_type, env=None, runner=subprocess.run):
    """Clone into a managed directory with that launch's credential, never the host's own login."""
    destination = os.path.realpath(os.path.expanduser(frame.path))
    env = dict(os.environ if env is None else env)
    state = Path(env.get("HOME") or Path.home()) / ".cache/rootedops-github/clone"
    parent = os.path.dirname(destination)
    managed = client.managed_environment(parent, env, state)
    managed[client.WORKSPACE_ENV] = destination
    try:
        done = runner([sys.executable, str(Path(__file__).resolve().parent / "omnigent_github_client.py"),
                       "clone", frame.url, destination],
                      cwd=parent, env=managed, capture_output=True, text=True, timeout=400, check=False)
        error = None if done.returncode == 0 else (done.stderr.strip()[-300:] or "rootedops: clone failed")
    except (OSError, subprocess.TimeoutExpired):
        error = "rootedops: the managed clone could not run or timed out"
    if error:
        return result_type(request_id=frame.request_id, status="failed", error=error, error_code="clone_failed")
    return result_type(request_id=frame.request_id, status="ok", path=destination)


def install_clone(client, connect, result_type):
    original = getattr(connect, "clone_repository", None)
    if original is None:
        raise RuntimeError("Omnigent is not supported by the RootedOps host launcher: no clone_repository")

    def clone(frame):
        if client.MANAGED_PATH.search(os.path.realpath(os.path.expanduser(frame.path))):
            return managed_clone(client, frame, result_type)
        return original(frame)

    connect.clone_repository = clone


def install(client, connect, version):
    """Wrap the runner environment builder, or raise if this Omnigent is not supported."""
    original = getattr(connect, "_build_runner_env", None)
    if version not in SUPPORTED or original is None or "workspace" not in inspect.signature(original).parameters:
        raise RuntimeError(f"Omnigent {version} is not supported by the RootedOps host launcher "
                           f"(tested: {', '.join(SUPPORTED)})")

    def build(*args, **kwargs):
        env = original(*args, **kwargs)
        return runner_environment(client, env, kwargs["workspace"])

    connect._build_runner_env = build


def record_launcher(client, home=None):
    """Let a deployment see that this service still runs older launcher code."""
    state = Path(home or Path.home()) / client.HOST_STATE
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(f"{client.LOADED} {os.getpid()}\n", encoding="utf-8")
    except OSError:
        print("rootedops: could not record the loaded launcher", file=sys.stderr)


def main():
    from omnigent.host import connect, service_entry
    from omnigent.host.frames import HostCloneRepositoryResultFrame
    from omnigent.version import VERSION

    try:
        client = _client()
        install(client, connect, VERSION)
        install_clone(client, connect, HostCloneRepositoryResultFrame)
    except RuntimeError as exc:
        print(f"rootedops: {exc}", file=sys.stderr)
        return 78
    record_launcher(client)
    return service_entry.main()


if __name__ == "__main__":
    sys.exit(main())
