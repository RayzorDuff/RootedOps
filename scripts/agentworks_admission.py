#!/usr/bin/env python3
"""Check the broker configuration, and turn capacity admission on or off with a way back (#216, #368).

Loaded by the broker's command line; run as root. A change is validated before it is written, the previous file
is kept, the restart is waited for, and a broker that does not become ready gets the previous file back.
Nothing here grants, revokes or reads a credential, and no configuration value is printed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time

SERVICE = "rootedops-github-broker"
POLICY = "/etc/agentworks/capacity.json"
REQUIRED = ("app_id", "installation_id", "private_key", "worker_accounts")
LIFECYCLE = ("archive", "terminate_residual")


def problems(config, capacity):
    """What is wrong with the optional settings; names only, never values."""
    found = []
    admission = config.get("admission")
    if admission is not None:
        if not isinstance(admission, dict) or set(admission) - {"policy"}:
            found.append('"admission" must be an object with at most "policy"')
        else:
            path = admission.get("policy")
            if path is not None and not (isinstance(path, str) and path.startswith("/")):
                found.append('"admission.policy" must be an absolute path')
            else:
                try:
                    capacity.load_policy(path)
                except capacity.CapacityError as exc:
                    found.append(str(exc))
    lifecycle = config.get("lifecycle")
    if lifecycle is not None and (not isinstance(lifecycle, dict) or set(lifecycle) - set(LIFECYCLE)
                                  or not all(type(v) is bool for v in lifecycle.values())):
        found.append('"lifecycle" takes only true or false for ' + ", ".join(LIFECYCLE))
    return found


def check(path, capacity):
    """The whole file, as the broker would read it at start. Returns a list of problems."""
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        return [f"the configuration cannot be read: {type(exc).__name__}"]
    except json.JSONDecodeError as exc:
        return [f"the configuration is not valid JSON at line {exc.lineno}, column {exc.colno}"]
    except ValueError:
        return ["the configuration is not valid UTF-8"]
    if not isinstance(config, dict):
        return ["the configuration must be a JSON object"]
    return [f"the configuration lacks {k}" for k in REQUIRED if not config.get(k)] + problems(config, capacity)


def _restart(runner):
    done = runner(["systemctl", "restart", SERVICE], capture_output=True, text=True, timeout=180)
    return done.returncode == 0


def wait_ready(ping, *, timeout=60, sleep=time.sleep, clock=time.monotonic):
    """The broker's own answer, or None when it does not answer in time."""
    deadline = clock() + timeout
    while True:
        try:
            return ping()
        except Exception:  # noqa: BLE001 - not listening yet, or not at all
            if clock() >= deadline:
                return None
            sleep(1)


def _write(path, text):
    temporary = path.with_name("." + path.name + ".new")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def change(action, path, capacity, ping, *, policy=POLICY, apply=False, runner=subprocess.run, **waiting):
    """``enable`` or ``disable`` admission. Without ``apply`` it only validates and reports."""
    path = Path(path)
    errors = check(path, capacity)
    if errors:
        return {"ok": False, "applied": False, "problems": errors,
                "next": "correct the configuration first; nothing was changed"}
    original = path.read_text(encoding="utf-8")
    config = json.loads(original)
    wanted = None if action == "disable" else {"policy": str(policy)}
    after = dict(config)
    after.pop("admission", None)
    if wanted:
        after["admission"] = wanted
    errors = problems(after, capacity)
    if errors:
        return {"ok": False, "applied": False, "problems": errors, "next": "nothing was changed"}
    try:
        running = ping().get("admission")
    except Exception:  # noqa: BLE001 - reported as unknown
        running = None
    # The file can differ from the running broker: any restart then applies what is on disk.
    report = {"ok": True, "action": action, "applied": False, "changes": after != config,
              "on_disk": "admission" in config, "running": running}
    if not apply:
        return report
    backup = path.with_name(path.name + ".previous")
    _write(backup, original)
    _write(path, json.dumps(after, indent=2) + "\n")
    expected = "enforced" if wanted else "off"
    state = wait_ready(ping, **waiting) if _restart(runner) else None
    if state and state.get("admission") == expected:
        return dict(report, applied=True, admission=expected, backup=str(backup))
    _write(path, original)
    back = wait_ready(ping, **waiting) if _restart(runner) else None
    return dict(report, ok=False, applied=False, rolled_back=True, broker_ready=back is not None,
                next=f"see: journalctl -u {SERVICE} -n 50" if back else
                f"the broker is still not answering: journalctl -u {SERVICE} -n 50")
