#!/usr/bin/env python3
"""Durable pending work across supervised waves, kept in the orchestration store (RootedOps #216).

This is not a scheduler: nothing here runs by itself, launches or grants. The supervised launcher asks it which
jobs are eligible, claims them, launches them after the operator's approval and records what its receipt proves.
A job that may have reached provisioning is ``uncertain`` and is never dispatched again.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

PRIORITIES = ("low", "normal", "high", "urgent")
OPEN = ("pending", "dispatching", "dispatched", "uncertain")
UNSTARTED = ("planned", "deferred", "waiting_dependency")  # receipt stages before anything is created
DEFAULT_DAYS = 7


class QueueError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise QueueError(message)


def _stamp(now):
    return now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def key_of(wave, name):
    return f"{wave}/{name}"


def rows(store):
    found = store.db.execute("SELECT job_key, seq, state, record FROM queue_jobs ORDER BY seq").fetchall()
    return [dict(json.loads(r["record"]), key=r["job_key"], state=r["state"], seq=r["seq"]) for r in found]


def _save(db, item):
    body = {k: v for k, v in item.items() if k not in ("key", "state", "seq")}
    db.execute("UPDATE queue_jobs SET state=?, record=? WHERE job_key=?",
               (item["state"], json.dumps(body, sort_keys=True), item["key"]))


def _item(store, key):
    found = next((r for r in rows(store) if r["key"] == key), None)
    require(found, "No such queued job: " + str(key))
    return found


def enqueue(store, info, now, *, days=DEFAULT_DAYS):
    """Add a validated manifest. The same job again changes nothing; a different one under its name is refused."""
    require(0 < days <= 30, "A queued job lapses after 1 to 30 days")
    wave, added, unchanged = info["wave_id"], [], []
    local = {job["id"] for job in info["sessions"]}
    with store.transaction() as db:
        known = {r["key"]: r for r in rows(store)}
        seq = max((r["seq"] for r in known.values()), default=0)
        for job in info["sessions"]:
            key = key_of(wave, job["id"])
            digest = hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest()
            if key in known:
                require(known[key]["digest"] == digest,
                        f"{key} is already queued with other content; use a new wave_id")
                unchanged.append(key)
                continue
            after = [n if "/" in n else key_of(wave, n) for n in job.get("after", [])]
            # Only jobs already queued, or of this manifest (checked for cycles), so no cycle can form.
            missing = [a for a in after if a not in known and not (a.startswith(wave + "/")
                                                                  and a.split("/", 1)[1] in local)]
            require(not missing, f"{key} depends on jobs that are not queued: " + ", ".join(missing))
            seq += 1
            record = {"wave": wave, "job": dict(job, after=after), "digest": digest, "after": after,
                      "priority": job.get("priority", "normal"), "queued_at": _stamp(now),
                      "expires_at": _stamp(now + dt.timedelta(days=days))}
            db.execute("INSERT INTO queue_jobs VALUES (?,?,?,?)",
                       (key, seq, "pending", json.dumps(record, sort_keys=True)))
            added.append(key)
    return {"added": added, "unchanged": unchanged}


def expire(store, now):
    with store.transaction() as db:
        for item in rows(store):
            if item["state"] == "pending" and item["expires_at"] <= _stamp(now):
                _save(db, dict(item, state="expired"))


def status(store, now):
    expire(store, now)
    items = rows(store)
    states = {r["key"]: r["state"] for r in items}
    out = []
    for item in items:
        row = {k: item[k] for k in ("key", "state", "priority", "queued_at", "expires_at", "reasons", "session",
                                    "assignment", "receipt") if item.get(k)}
        unmet = [a for a in item["after"] if states.get(a) != "done"]
        if item["state"] == "pending" and unmet:
            dead = [a for a in unmet if states.get(a) in ("cancelled", "expired")]
            row["blocked"] = ("a dependency will never finish: " + ", ".join(dead) if dead
                              else "after " + ", ".join(unmet))
        out.append(row)
    return {"jobs": out, "eligible": [r["key"] for r in eligible(store, now)]}


def eligible(store, now):
    """Pending, unexpired, dependencies confirmed done: by priority, then age."""
    items = rows(store)
    done = {r["key"] for r in items if r["state"] == "done"}
    ready = [r for r in items if r["state"] == "pending" and r["expires_at"] > _stamp(now)
             and set(r["after"]) <= done]
    return sorted(ready, key=lambda r: (-PRIORITIES.index(r["priority"]), r["seq"]))


def claim(store, assignments, receipt):
    """Mark jobs as being dispatched, all or none. ``assignments`` maps job key to assignment ID."""
    with store.transaction() as db:
        for key, assignment in assignments.items():
            item = _item(store, key)
            require(item["state"] == "pending", f"{key} is {item['state']}, not pending")
            _save(db, dict(item, state="dispatching", assignment=assignment, receipt=str(receipt), reasons=None))


def settle(store, stages):
    """Apply a wave receipt's per-job stages to claimed jobs; ``{}`` means no receipt was ever written."""
    with store.transaction() as db:
        for item in rows(store):
            if item["state"] != "dispatching" or item["key"] not in stages:
                continue
            found = stages[item["key"]]
            stage = found.get("stage", "planned")
            if stage == "dispatched":
                _save(db, dict(item, state="dispatched", session=found.get("session")))
            elif stage in UNSTARTED:
                _save(db, dict(item, state="pending", assignment=None, reasons=found.get("reasons")))
            else:
                _save(db, dict(item, state="uncertain", session=found.get("session"),
                               reasons=[f"stopped at {stage}; inspect, it is not retried"]))


def recover(store, read_receipt):
    """After a crash. Call only while holding the queue lock, so that no launcher is still working."""
    claimed = [r for r in rows(store) if r["state"] == "dispatching"]
    for path in sorted({r["receipt"] for r in claimed}):
        jobs = read_receipt(path)
        settle(store, {r["key"]: jobs.get(r["key"], {}) for r in claimed if r["receipt"] == path})


def finish(store, key, state):
    """The operator's confirmation: ``done`` releases dependants, ``cancelled`` drops the job."""
    allowed = {"done": ("dispatched", "uncertain"), "cancelled": ("pending", "uncertain", "expired")}[state]
    with store.transaction() as db:
        item = _item(store, key)
        if item["state"] != state:
            require(item["state"] in allowed, f"{key} is {item['state']}; {state} applies to: " + ", ".join(allowed))
            _save(db, dict(item, state=state))
    return {"key": key, "state": state}
