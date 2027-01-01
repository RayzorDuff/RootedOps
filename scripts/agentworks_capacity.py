#!/usr/bin/env python3
"""Physical-host capacity observation and admission decisions (#216).

Every worker account on one machine shares its CPU, memory, disk and processes, so capacity is accounted per
machine, never per account. This module only reads ``/proc``, ``/sys/fs/cgroup`` and ``statvfs`` and decides;
it starts, stops and changes nothing. The GitHub broker holds the admission ledger and calls it under its lock,
so two launches cannot both take the last headroom.

Rules that matter:

* Missing, stale or incomplete telemetry defers. It is never read as spare capacity.
* Swap occupancy alone is only a note. Active paging, pressure (PSI) and low available memory defer.
* A lease, a session record or an assignment is not consumption. Consumption is what is measured, plus the
  estimates of admissions too new to show up in the measurements.
* Process command lines and environments are never reported; only the session identifiers needed to attribute.

Estimates and thresholds come from ``capacity.json`` and are unmeasured until accepted on the host.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import time

KIND = "rootedops.host_capacity_observation"
SCHEMA_VERSION = 1
HERE = Path(__file__).resolve().parent
PRIORITIES = ("low", "normal", "high", "urgent")
ESTIMATES = ("cpu", "memory_mb", "disk_mb", "inodes")
SESSION_KEYS = ("OMNIGENT_TERMINAL_LAUNCH_SESSION_ID", "OMNIGENT_RUNNER_PRIMARY_SESSION_ID",
                "OMNIGENT_SESSION_ID")
WORKSPACE_KEY = "ROOTEDOPS_GH_WORKSPACE"
LIVE = ("reserved", "started")


class CapacityError(ValueError):
    pass


def _number(value, minimum=0):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
        and value >= minimum


# ------------------------------------------------------------------- policy

def default_policy_path():
    installed = HERE / "capacity.json"
    return installed if installed.is_file() else HERE.parent / "config" / "agentworks" / "capacity.json"


def validate_policy(policy):
    """A policy with a missing or nonsensical value is refused, never silently completed."""
    def check(condition, what):
        if not condition:
            raise CapacityError(f"capacity policy: {what}")

    check(isinstance(policy, dict) and policy.get("schema_version") == SCHEMA_VERSION, "unsupported schema")
    for section, keys in (("observation", ("sample_seconds", "max_age_seconds")),
                          ("reserve", ("cpu", "memory_mb", "disk_mb", "inode_fraction")),
                          ("limits", ("cpu_some_avg60_pct", "memory_some_avg60_pct", "memory_full_avg60_pct",
                                      "io_full_avg60_pct", "swap_paging_pages_per_second",
                                      "swap_used_note_fraction")),
                          ("admission", ("unstarted_ttl_seconds", "warmup_seconds", "cooldown_seconds"))):
        values = policy.get(section)
        check(isinstance(values, dict) and all(_number(values.get(k)) for k in keys),
              f"{section} needs non-negative " + ", ".join(keys))
    check(0 < policy["observation"]["sample_seconds"] <= 10, "sample_seconds must be 0-10")
    ceilings = policy.get("ceilings")
    check(isinstance(ceilings, dict), "ceilings are required")
    for key in ("host_sessions", "unsettled_admissions"):
        check(ceilings.get(key) is None or _number(ceilings.get(key)), f"ceilings.{key} is a number or null")
    for key in ("account_sessions", "harness_sessions"):
        check(isinstance(ceilings.get(key, {}), dict) and all(_number(v) for v in ceilings.get(key, {}).values()),
              f"ceilings.{key} maps names to numbers")
    workloads = policy.get("workloads")
    check(isinstance(workloads, dict) and workloads and policy.get("default_workload") in workloads,
          "workloads must include default_workload")
    for name, entry in workloads.items():
        check(all(_number(entry.get(k)) for k in ESTIMATES) and isinstance(entry.get("locks"), list),
              f"workload {name} needs {', '.join(ESTIMATES)} and locks")
    paths = policy.get("disk_paths")
    check(isinstance(paths, list) and paths and all(isinstance(p, str) and p.startswith("/") for p in paths),
          "disk_paths are absolute paths")
    return policy


def load_policy(path=None):
    path = Path(path or default_policy_path())
    try:
        return validate_policy(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        if isinstance(exc, CapacityError):
            raise
        raise CapacityError(f"capacity policy is unreadable: {type(exc).__name__}") from None


# -------------------------------------------------------------- observation

def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _cpu_times(proc):
    """(busy, total, vcpus) from /proc/stat."""
    text = _read(proc / "stat") or ""
    first = re.search(r"^cpu +(.+)$", text, re.MULTILINE)
    if not first:
        return None
    ticks = [int(v) for v in first.group(1).split()[:8]]  # guest time is already inside user and nice
    idle = sum(ticks[3:5])  # idle and iowait
    return sum(ticks) - idle, sum(ticks), len(re.findall(r"^cpu\d+ ", text, re.MULTILINE))


def _paging(proc):
    found = dict(re.findall(r"^(pswpin|pswpout) (\d+)$", _read(proc / "vmstat") or "", re.MULTILINE))
    return int(found["pswpin"]) + int(found["pswpout"]) if len(found) == 2 else None


def _pressure(proc, name):
    text = _read(proc / "pressure" / name)
    if text is None:
        return None
    return {kind: {"avg10": float(a), "avg60": float(b), "avg300": float(c)}
            for kind, a, b, c in re.findall(r"^(some|full) avg10=([\d.]+) avg60=([\d.]+) avg300=([\d.]+)",
                                            text, re.MULTILINE)} or None


def _meminfo(proc):
    values = {k: int(v) // 1024 for k, v in
              re.findall(r"^(\w+):\s+(\d+) kB", _read(proc / "meminfo") or "", re.MULTILINE)}
    if "MemAvailable" not in values or "MemTotal" not in values:
        return None
    return {"total_mb": values["MemTotal"], "available_mb": values["MemAvailable"],
            "swap_total_mb": values.get("SwapTotal"), "swap_free_mb": values.get("SwapFree")}


def _cpu_max(path):
    parts = (_read(path) or "").split()
    if len(parts) == 2 and parts[0] != "max" and int(parts[1]) > 0:
        return int(parts[0]) / int(parts[1])
    return None


def _account_limits(cgroup, uid):
    base = cgroup / "user.slice" / f"user-{uid}.slice"
    limit, used = (_read(base / "memory.max") or "").strip(), (_read(base / "memory.current") or "").strip()
    out = {"cpu_limit": _cpu_max(base / "cpu.max"), "memory_headroom_mb": None}
    if limit.isdigit() and used.isdigit():
        out["memory_headroom_mb"] = max(0, int(limit) - int(used)) // (1024 * 1024)
    return out


def _disk(path, statvfs):
    try:
        found = statvfs(path)
    except OSError:
        return None
    return {"free_mb": found.f_bavail * found.f_frsize // (1024 * 1024), "free_inodes": found.f_favail,
            "free_inode_fraction": round(found.f_favail / found.f_files, 4) if found.f_files else None}


def _within(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def _processes(proc, accounts):
    """Worker processes grouped into executions. ``accounts`` maps UID to account name.

    A process counts as part of an execution when it carries a session or workspace marker, or works inside a
    managed workspace. Others (host daemons, shells) are only counted. ``complete`` is False when any worker
    process could not be inspected, so that absence is then never taken as proof that work ended.
    """
    groups, other, complete = {}, {}, True
    try:
        entries = [e for e in os.listdir(proc) if e.isdigit()]
    except OSError:
        return {"complete": False, "executions": [], "other_processes": {}}
    for pid in entries:
        status = _read(proc / pid / "status")
        if status is None:
            continue  # exited
        uid = re.search(r"^Uid:\s+(\d+)", status, re.MULTILINE)
        account = uid and accounts.get(int(uid.group(1)))
        if not account:
            continue
        rss = re.search(r"^VmRSS:\s+(\d+) kB", status, re.MULTILINE)
        try:
            raw = (proc / pid / "environ").read_bytes().split(b"\0")
            cwd = os.readlink(proc / pid / "cwd")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            complete = False
            continue
        env = dict(i.decode("utf-8", "replace").split("=", 1) for i in raw if b"=" in i)
        session = next((env[k] for k in SESSION_KEYS if env.get(k)), None)
        codex = re.search(r"/codex-native/([0-9a-f]{32})(?:/|$)", env.get("CODEX_HOME", ""))
        workspace = env.get(WORKSPACE_KEY) or None
        if workspace is None:
            managed = re.match(r"(.*/omnigent-workspaces/managed/[^/]+)", cwd)
            workspace = managed.group(1) if managed else None
        key = (account, session or (codex and "codex:" + codex.group(1)) or workspace)
        if key[1] is None:
            other[account] = other.get(account, 0) + 1
            continue
        group = groups.setdefault(key, {"account": account, "session_id": session, "workspace": workspace,
                                        "codex_key": codex.group(1) if codex else None,
                                        "processes": 0, "rss_mb": 0, "programs": []})
        group["workspace"] = group["workspace"] or workspace
        group["processes"] += 1
        group["rss_mb"] += int(rss.group(1)) // 1024 if rss else 0
        name = (_read(proc / pid / "comm") or "").strip()[:32]
        if name and name not in group["programs"] and len(group["programs"]) < 12:
            group["programs"].append(name)
    for group in groups.values():
        group["programs"].sort()
    return {"complete": complete, "executions": [groups[k] for k in sorted(groups, key=str)],
            "other_processes": other}


def machine_identity(etc=Path("/etc")):
    """A stable, non-reversible name for this machine; the raw machine ID is not reported."""
    text = (_read(etc / "machine-id") or "").strip()
    return hashlib.sha256(b"rootedops-capacity\0" + text.encode()).hexdigest()[:16] if text else None


def observe(accounts, disk_paths, *, sample_seconds=2, proc=Path("/proc"), cgroup=Path("/sys/fs/cgroup"),
            etc=Path("/etc"), statvfs=os.statvfs, clock=time.time, sleep=time.sleep):
    """One bounded, read-only sample. ``missing`` names whatever could not be measured."""
    proc, cgroup = Path(proc), Path(cgroup)
    before, paged = _cpu_times(proc), _paging(proc)
    sleep(sample_seconds)
    after, paged_after = _cpu_times(proc), _paging(proc)
    cpu = None
    if before and after and after[1] > before[1]:
        limit = _cpu_max(cgroup / "cpu.max")
        vcpus = min(after[2], limit) if limit else after[2]
        load = (_read(proc / "loadavg") or "").split()
        cpu = {"vcpus": vcpus, "utilization": round((after[0] - before[0]) / (after[1] - before[1]), 4),
               "load1": float(load[0]) if load else None,
               "load5": float(load[1]) if len(load) > 1 else None}
    paging = None if paged is None or paged_after is None else round((paged_after - paged) / sample_seconds, 1)
    found = {"kind": KIND, "schema_version": SCHEMA_VERSION, "source": "procfs", "observed_at": clock(),
             "sample_seconds": sample_seconds, "machine": machine_identity(Path(etc)), "cpu": cpu,
             "memory": _meminfo(proc), "swap_paging_pages_per_second": paging,
             "pressure": {n: _pressure(proc, n) for n in ("cpu", "memory", "io")},
             "disk": {p: _disk(p, statvfs) for p in disk_paths},
             "accounts": {name: _account_limits(cgroup, uid) for uid, name in sorted(accounts.items())},
             "processes": _processes(proc, accounts)}
    found["missing"] = sorted(
        [k for k in ("machine", "cpu", "memory", "swap_paging_pages_per_second") if found[k] is None]
        + [f"pressure.{n}" for n, v in found["pressure"].items() if v is None]
        + [f"disk.{p}" for p, v in found["disk"].items() if v is None])
    return found


# ------------------------------------------------------------------- ledger

def unsettled(row, policy, now):
    """Admitted but too new to be visible in measurements, so its estimate still counts."""
    if row["state"] == "reserved":
        return True
    return row["state"] == "started" and now - row["started_at"] < policy["admission"]["warmup_seconds"]


def _runs(execution, row):
    if row.get("session_id"):
        if execution["session_id"] == row["session_id"]:
            return True
        if execution.get("codex_key") == hashlib.sha256(row["session_id"].encode()).hexdigest()[:32]:
            return True
    return bool(row.get("workspace") and execution.get("workspace")
                and _within(execution["workspace"], row["workspace"]))


def reconcile(rows, observation, assignment_states, policy, now):
    """State changes the evidence supports. Repeating it changes nothing more.

    ``assignment_states`` maps assignment ID to its state. Nothing is released because processes are merely
    absent while its assignment is open, or when process inspection was incomplete.
    """
    changes, processes = [], (observation or {}).get("processes") or {"complete": False, "executions": []}
    for row in rows:
        if row["state"] not in LIVE:
            continue
        running = any(_runs(e, row) for e in processes["executions"])
        if row["state"] == "reserved":
            if running:
                changes.append((row["id"], "started", "execution observed"))
            elif processes["complete"] and row["expires_at"] <= now:
                changes.append((row["id"], "released", "not started in time"))
        elif not running and processes["complete"] and assignment_states.get(row["id"]) != "active":
            changes.append((row["id"], "released", "assignment ended and no execution observed"))
    return changes


def _active(rows, observation, policy, now):
    """Executions that occupy a ceiling: observed ones, plus unsettled admissions not yet observed."""
    executions = (observation.get("processes") or {}).get("executions", [])
    found = [{"account": e["account"], "harness": next((r.get("harness") for r in rows if _runs(e, r)), None)}
             for e in executions]
    found += [{"account": r["account"], "harness": r.get("harness")} for r in rows
              if r["state"] in LIVE and unsettled(r, policy, now) and not any(_runs(e, r) for e in executions)]
    return found


# --------------------------------------------------------------- assessment

def reason(code, detail, **facts):
    item = {"code": code, "detail": detail}
    if facts:
        item["facts"] = facts
    return item


def telemetry_problems(observation, policy, now):
    if not isinstance(observation, dict) or observation.get("kind") != KIND:
        return [reason("telemetry_unavailable", "there is no capacity observation")]
    age = now - observation.get("observed_at", 0)
    if age > policy["observation"]["max_age_seconds"] or age < -5:
        return [reason("telemetry_stale", "the capacity observation is not current", age_seconds=round(age))]
    problems = []
    if observation.get("missing"):
        problems.append(reason("telemetry_incomplete", "part of the host could not be measured",
                               missing=observation["missing"]))
    if not (observation.get("processes") or {}).get("complete"):
        problems.append(reason("processes_unattributed", "not every worker process could be inspected"))
    return problems


def pressure_reasons(observation, policy):
    """Whether the host is already under strain, independent of what is asked for."""
    limits, found = policy["limits"], []
    for name, kind, key in (("cpu", "some", "cpu_some_avg60_pct"), ("memory", "some", "memory_some_avg60_pct"),
                            ("memory", "full", "memory_full_avg60_pct"), ("io", "full", "io_full_avg60_pct")):
        measured = ((observation["pressure"].get(name) or {}).get(kind) or {}).get("avg60")
        if measured is None:
            found.append(reason("telemetry_incomplete", f"no {name} '{kind}' pressure reading"))
        elif measured > limits[key]:
            found.append(reason(f"{name}_pressure", f"{name} pressure is above the limit",
                                avg60=measured, limit=limits[key], kind=kind))
    rate = observation.get("swap_paging_pages_per_second")
    if rate is not None and rate > limits["swap_paging_pages_per_second"]:
        found.append(reason("swap_paging", "the host is actively paging", pages_per_second=rate,
                            limit=limits["swap_paging_pages_per_second"]))
    return found


def notes_for(observation, policy):
    memory = observation.get("memory") or {}
    total, free = memory.get("swap_total_mb"), memory.get("swap_free_mb")
    if total and free is not None and (total - free) / total > policy["limits"]["swap_used_note_fraction"]:
        return [reason("swap_occupied", "swap is well used; on its own this is not evidence of current paging",
                       used_mb=total - free, total_mb=total)]
    return []


def request_problems(request, policy):
    if not isinstance(request, dict) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", str(request.get("id") or "")):
        return [reason("request_invalid", "a request needs a short ID")]
    if request.get("workload", policy["default_workload"]) not in policy["workloads"]:
        return [reason("workload_unknown", "the workload class is not in the policy",
                       workload=request.get("workload"))]
    return []


def assess(request, observation, rows, policy, now):
    """One request against the observation and the live ledger.

    ``refuse`` means no amount of waiting helps under this policy; ``defer`` means try again later.
    """
    invalid = request_problems(request, policy)
    if invalid:
        return {"decision": "refuse", "reasons": invalid, "notes": []}
    blocked = telemetry_problems(observation, policy, now)
    if blocked:
        return {"decision": "defer", "reasons": blocked, "notes": []}
    workload = request.get("workload", policy["default_workload"])
    need, reserve = policy["workloads"][workload], policy["reserve"]
    account, harness = request.get("account"), request.get("harness")
    cpu, memory = observation["cpu"], observation["memory"]
    never, later = [], pressure_reasons(observation, policy)

    if account not in observation["accounts"]:
        never.append(reason("account_unknown", "the account is not a configured worker", account=account))
    if need["cpu"] > cpu["vcpus"] - reserve["cpu"]:
        never.append(reason("workload_exceeds_host_cpu", "this workload cannot fit beside the reserve",
                            needs=need["cpu"], vcpus=cpu["vcpus"], reserve=reserve["cpu"]))
    if need["memory_mb"] > memory["total_mb"] - reserve["memory_mb"]:
        never.append(reason("workload_exceeds_host_memory", "this workload cannot fit beside the reserve",
                            needs_mb=need["memory_mb"], total_mb=memory["total_mb"]))

    live = [r for r in rows if r["state"] in LIVE]
    pending = [r for r in live if unsettled(r, policy, now)]
    held = {k: sum(r["estimate"][k] for r in pending) for k in ESTIMATES}
    # Runnable load and measured utilization disagree under bursts; take the worse one.
    busy = max(cpu["utilization"] * cpu["vcpus"], cpu["load1"] or 0)
    if busy + held["cpu"] + need["cpu"] > cpu["vcpus"] - reserve["cpu"]:
        later.append(reason("cpu_headroom", "not enough CPU beside the production reserve", busy=round(busy, 2),
                            reserved=held["cpu"], needs=need["cpu"], vcpus=cpu["vcpus"], reserve=reserve["cpu"]))
    if memory["available_mb"] - held["memory_mb"] - need["memory_mb"] < reserve["memory_mb"]:
        later.append(reason("memory_headroom", "not enough available memory beside the production reserve",
                            available_mb=memory["available_mb"], reserved_mb=held["memory_mb"],
                            needs_mb=need["memory_mb"], reserve_mb=reserve["memory_mb"]))
    limit = observation["accounts"].get(account) or {}
    if limit.get("memory_headroom_mb") is not None and limit["memory_headroom_mb"] < need["memory_mb"] + sum(
            r["estimate"]["memory_mb"] for r in pending if r["account"] == account):
        later.append(reason("account_memory_limit", "the account's own memory limit has too little room",
                            headroom_mb=limit["memory_headroom_mb"]))
    if limit.get("cpu_limit") is not None and need["cpu"] > limit["cpu_limit"]:
        never.append(reason("account_cpu_limit", "the account's CPU limit is below this workload",
                            limit=limit["cpu_limit"]))
    for path, disk in observation["disk"].items():
        if disk["free_mb"] - held["disk_mb"] - need["disk_mb"] < reserve["disk_mb"]:
            later.append(reason("disk_headroom", "not enough free disk", path=path, free_mb=disk["free_mb"]))
        fraction = disk["free_inode_fraction"]
        if fraction is not None and (fraction < reserve["inode_fraction"]
                                     or disk["free_inodes"] - held["inodes"] - need["inodes"] < 0):
            later.append(reason("inode_headroom", "not enough free inodes", path=path,
                                free_inode_fraction=fraction))
    active = _active(live, observation, policy, now)
    ceilings = policy["ceilings"]
    for code, limit_value, count in (
            ("host_session_ceiling", ceilings.get("host_sessions"), len(active)),
            ("account_session_ceiling", ceilings.get("account_sessions", {}).get(account),
             sum(a["account"] == account for a in active)),
            ("harness_session_ceiling", ceilings.get("harness_sessions", {}).get(harness),
             sum(a["harness"] == harness for a in active)),
            ("unsettled_admission_ceiling", ceilings.get("unsettled_admissions"), len(pending))):
        if limit_value is None:
            continue
        if limit_value == 0:
            never.append(reason(code, "the policy allows none", limit=0))
        elif count >= limit_value:
            later.append(reason(code, "the configured ceiling is reached", count=count, limit=limit_value))
    for lock in need["locks"]:
        holder = next((r["id"] for r in live if lock in r.get("locks", [])), None)
        if holder:
            later.append(reason("exclusive_resource_held", "an exclusive resource is in use", lock=lock,
                                holder=holder))
    if never:
        return {"decision": "refuse", "reasons": never + later, "notes": notes_for(observation, policy)}
    return {"decision": "defer" if later else "admit", "reasons": later, "notes": notes_for(observation, policy)}


def new_row(request, policy, now):
    workload = request.get("workload", policy["default_workload"])
    need = policy["workloads"][workload]
    return {"id": request["id"], "account": request.get("account"), "harness": request.get("harness"),
            "workload": workload, "workspace": request.get("workspace"), "session_id": None,
            "estimate": {k: need[k] for k in ESTIMATES}, "locks": list(need["locks"]), "state": "reserved",
            "created_at": now, "started_at": None,
            "expires_at": now + policy["admission"]["unstarted_ttl_seconds"]}


def plan_admissions(requests, observation, rows, policy, now, *, hold=None, cooling_until=0):
    """Decide a list in the given order; each admission counts against the ones after it.

    An ID that already holds a live admission is returned as ``already_admitted`` and is not counted twice.
    """
    rows, decisions, admitted = list(rows), [], []
    for request in requests:
        existing = next((r for r in rows if r["state"] in LIVE and isinstance(request, dict)
                         and r["id"] == request.get("id")), None)
        if hold:
            result = {"decision": "defer", "notes": [],
                      "reasons": [reason("maintenance_hold", "no new work starts while held", hold=hold)]}
        elif existing:
            same = all(existing.get(k) == request.get(k) for k in ("account", "workspace"))
            result = {"decision": "already_admitted" if same else "refuse", "notes": [],
                      "reasons": [] if same else [reason("admission_conflict",
                                                         "this ID is admitted for different work")]}
        elif cooling_until > now:
            result = {"decision": "defer", "notes": [],
                      "reasons": [reason("pressure_cooldown", "the host was recently under pressure",
                                         seconds_left=round(cooling_until - now))]}
        else:
            result = assess(request, observation, rows, policy, now)
        if result["decision"] == "admit":
            row = new_row(request, policy, now)
            rows.append(row)
            admitted.append(row)
        decisions.append({"id": request.get("id") if isinstance(request, dict) else None, **result})
    return decisions, admitted


def admissible_now(observation, rows, policy, now, account, limit=12):
    """How many more of each workload class would be admitted now, for explanation and routing."""
    found = {}
    for workload in policy["workloads"]:
        requests = [{"id": f"probe-{i}", "account": account, "workload": workload} for i in range(limit)]
        found[workload] = len(plan_admissions(requests, observation, rows, policy, now)[1])
    return found
