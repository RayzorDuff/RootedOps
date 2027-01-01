#!/usr/bin/env python3
"""Find, and on request end, the processes one worker session owns (RootedOps #212, #331).

A process is a target only with positive evidence, checked again immediately before it is signalled:

* it runs under the assignment's own account, and
* it carries the session's marker, no marker of another open assignment and no other session's runner, or
* it carries no session marker at all and works inside the assignment's own managed workspace.

Names, users and PIDs alone never select anything. Signals go through a pidfd opened before the evidence is
read again, so a reused PID is not signalled. Anything that cannot be inspected makes the result
``unconfirmed``, never ``absent``. Host daemons and login services are never targets. Standard library, Linux.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import signal
import time

SESSION_KEYS = ("OMNIGENT_TERMINAL_LAUNCH_SESSION_ID", "OMNIGENT_RUNNER_PRIMARY_SESSION_ID",
                "OMNIGENT_SESSION_ID")
WORKSPACE_KEY = "ROOTEDOPS_GH_WORKSPACE"
PROTECTED = ("systemd", "(sd-pam)", "sshd", "dbus-daemon")
CODEX = re.compile(r"/codex-native/([0-9a-f]{32})(?:/|$)")


def inside(path, root):
    return bool(path and root) and (path == root or path.startswith(root.rstrip("/") + "/"))


def managed_workspace(path, home):
    """``path`` if it is exactly one AgentWorks workspace of that account, reached without symlinks; else None."""
    base = os.path.join(home, "omnigent-workspaces", "managed")
    if not isinstance(path, str) or os.path.dirname(path) != base or os.path.basename(path).startswith("."):
        return None
    return path if os.path.realpath(path) == path else None


class Host:
    """The kernel interfaces used, replaceable in tests."""

    def __init__(self, proc="/proc", *, pidfd_open=None, send=None, close=os.close, sleep=time.sleep,
                 clock=time.monotonic):
        self.proc = Path(proc)
        self.pidfd_open = pidfd_open or os.pidfd_open
        self.send = send or signal.pidfd_send_signal
        self.close, self.sleep, self.clock = close, sleep, clock

    def process(self, pid, uid):
        """Identity and evidence of one of ``uid``'s live processes; None if gone or not theirs."""
        base = self.proc / str(pid)
        try:
            status = (base / "status").read_text(errors="replace")
            owner = re.search(r"^Uid:\s+(\d+)", status, re.MULTILINE)
            if not owner or int(owner.group(1)) != uid:
                return None
            # Field 22, counted after the command name, which may itself contain spaces and brackets.
            fields = (base / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()
            if fields[0] in ("Z", "X"):
                return None
        except (FileNotFoundError, ProcessLookupError):
            return None
        except (OSError, IndexError):
            return {"pid": pid, "unreadable": True}
        try:
            raw = (base / "environ").read_bytes().split(b"\0")
            cwd = os.readlink(base / "cwd")
            command = (base / "cmdline").read_bytes().split(b"\0")
            name = (base / "comm").read_text(errors="replace").strip()[:32]
        except (FileNotFoundError, ProcessLookupError):
            return None
        except OSError:
            return {"pid": pid, "unreadable": True}
        env = dict(i.decode("utf-8", "replace").split("=", 1) for i in raw if b"=" in i)
        codex = CODEX.search(env.get("CODEX_HOME", ""))
        words = [c.decode("utf-8", "replace") for c in command if c]
        daemon = any(os.path.basename(w) == "omnigent" and words[i + 1:i + 2] == ["host"]
                     for i, w in enumerate(words))
        return {"pid": pid, "start": fields[19], "name": name, "cwd": cwd.removesuffix(" (deleted)"),
                "sessions": {env[k] for k in SESSION_KEYS if env.get(k)}, "runner": env.get(SESSION_KEYS[1]) or None,
                "codex": codex and codex.group(1),
                "workspace": env.get(WORKSPACE_KEY) or None, "protected": daemon or name in PROTECTED}

    def processes(self, uid):
        try:
            entries = [int(e) for e in os.listdir(self.proc) if e.isdigit()]
        except OSError:
            return [], False
        found = [p for p in (self.process(pid, uid) for pid in sorted(entries)) if p]
        return [p for p in found if not p.get("unreadable")], not any(p.get("unreadable") for p in found)


def _codex_key(session):
    return hashlib.sha256(session.encode()).hexdigest()[:32]


def classify(process, target):
    """``owned``, ``foreign`` (in the workspace but provably or possibly another's) or None (unrelated)."""
    session, workspace = target.get("session"), target.get("workspace")
    here = inside(process["cwd"], workspace) or bool(workspace) and process["workspace"] == workspace
    others = target.get("other_sessions") or ()
    if process["pid"] in (1, os.getpid()) or process["protected"]:
        return None
    marked = bool(process["sessions"] or process["codex"])
    if marked:
        mine = bool(session) and (session in process["sessions"] or process["codex"] == _codex_key(session))
        shared = any(o in process["sessions"] or process["codex"] == _codex_key(o) for o in others)
        # Another session's runner may have inherited this marker: its processes are not this session's.
        shared = shared or process.get("runner") not in (None, session)
        if mine and not shared:
            return "owned"
        return "foreign" if here else None
    if not here:
        return None
    if process["workspace"] not in (None, workspace) or any(
            inside(process["cwd"], o) or inside(o, workspace) for o in target.get("other_workspaces") or ()):
        return "foreign"
    return "owned"


def scan(host, target):
    processes, complete = host.processes(target["uid"])
    owned, foreign = [], []
    for item in processes:
        kind = classify(item, target)
        if kind:
            (owned if kind == "owned" else foreign).append(item)
    return owned, foreign, complete


def report(owned, foreign, complete):
    result = "residual" if owned else "unconfirmed" if foreign or not complete else "absent"
    return {"result": result, "complete": complete,
            "owned": [{"pid": p["pid"], "program": p["name"]} for p in owned],
            "foreign": [{"pid": p["pid"], "program": p["name"]} for p in foreign]}


def _signal(host, item, number, target):
    """Signal ``item`` only if the process behind the pidfd is still the one that was judged."""
    try:
        handle = host.pidfd_open(item["pid"])
    except OSError:
        return False
    try:
        now = host.process(item["pid"], target["uid"])
        if not now or now.get("unreadable") or now["start"] != item["start"] or classify(now, target) != "owned":
            return False
        host.send(handle, number)
        return True
    except OSError:
        return False
    finally:
        host.close(handle)


def end(host, target, *, apply=False, grace=10.0, allowed=lambda: True):
    """Terminate, then kill, the owned processes. Repeating it is harmless; ``allowed`` can stop it."""
    signalled, aborted = set(), False
    for number in (signal.SIGTERM, signal.SIGKILL) if apply else ():
        owned, _foreign, _complete = scan(host, target)
        if not owned:
            break
        if not allowed():
            aborted = True
            break
        signalled.update(p["pid"] for p in owned if _signal(host, p, number, target))
        deadline = host.clock() + grace
        while scan(host, target)[0] and host.clock() < deadline:
            host.sleep(0.2)
    return dict(report(*scan(host, target)), applied=apply, aborted=aborted, signalled=sorted(signalled))
