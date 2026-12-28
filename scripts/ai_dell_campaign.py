#!/usr/bin/env python3
"""Resumable overnight qualification of local Dell models through real Omnigent sessions (#286).

Extends the existing Dell tooling: the benchmark's Ollama client and resource state, the coding qualification suite,
the worker observation store and the session workspace manager. See docs/operations/dell-inference-qualification.md.

    plan      the prioritized matrix (contacts nothing)
    up/down   the isolated, sandboxed Omnigent stack
    prepare   independent workspaces for the next cells, and campaign.json for the issuer
    run       one cell at a time: admit, lock, load, open a session, verify confinement, supervise, grade, record
    status    cell states
    report    suitability per task category (a proposal; it changes no policy)

A cell runs only with an issuer-written qualification authorization. Nothing here can issue one.
"""

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import statistics
import sys
import threading
import time
import urllib.request

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parent / "docker" / "omnigent" / "enforcement"))
import ai_dell_coding_qualification as coding  # noqa: E402
import ai_dell_exercises as exercises  # noqa: E402
import ai_dell_inference_benchmark as benchmark  # noqa: E402
import ai_dell_stack as stack  # noqa: E402
import ai_dell_watchdog as watchdog  # noqa: E402
import ai_session_workspace as workspaces  # noqa: E402
import ai_worker_observations as observations  # noqa: E402
import rootedops_authz as authz  # noqa: E402

KIND = "rootedops.dell_campaign"
SUITE = "coding-suite"
# Operator priority. A model that is not installed is skipped with that reason.
PRIORITY = ("qwen4:35b-a3b", "qwen3.8:27b", "deepseek-r1:32b", "gemma4:31b", "qwen3-coder:30b", "gemma4:26b",
            "gpt-oss:20b", "deepseek-r1:70b", "deepseek-r1:14b", "gemma4:12b")
# Every model gets one substantial architecture, one development and one orchestration exercise before the rest.
FIRST_TASKS = ("architecture-deviation", SUITE, "orchestration-assignment")
NEEDS_WATCHDOG_HISTORY_GIB = 30      # the largest models wait until smaller cells have completed under supervision
FINISHED = ("passed", "failed", "unhealthy")
DEFAULT_CLEANUP_WAIT_SECONDS = 300
DEFAULT_CLEANUP_POLL_SECONDS = 15
DEFAULT_PRELOAD_LOG_INTERVAL = 60
MATRIX_ORDERS = ("task-first", "model-first")


class CampaignError(RuntimeError):
    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def utc_now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def all_tasks():
    return [*FIRST_TASKS, *(t for t in exercises.EXERCISES if t not in FIRST_TASKS)]


def matrix(models, tasks=None, rounds=1, *, order="task-first"):
    """Ordered ``(model, task, round)``. Three passing rounds are needed before anything can be proposed.

    ``task-first`` (default) interleaves every candidate model across each first-pass task so a single slow
    model cannot consume the whole window before other candidates are evaluated. ``model-first`` groups a
    model's first-pass tasks together.
    """
    if order not in MATRIX_ORDERS:
        raise ValueError(f"order must be one of {MATRIX_ORDERS}, not {order!r}")
    tasks = list(tasks or all_tasks())
    ordered = [m for m in PRIORITY if m in models] + sorted(m for m in models if m not in PRIORITY)
    first_tasks = [t for t in tasks if t in FIRST_TASKS]
    rest_tasks = [t for t in tasks if t not in FIRST_TASKS]
    out = []
    for number in range(1, rounds + 1):
        if order == "task-first":
            out += [(m, t, number) for t in first_tasks for m in ordered]
            out += [(m, t, number) for t in rest_tasks for m in ordered]
        else:
            out += [(m, t, number) for m in ordered for t in first_tasks]
            out += [(m, t, number) for m in ordered for t in rest_tasks]
    return out


def cell_id(model, task, number, context):
    slug = "".join(c if c.isalnum() else "-" for c in model).strip("-")
    return f"{slug}-{task}-c{context // 1024}k-r{number}"


class Campaign:
    def __init__(self, directory):
        self.dir = Path(directory).expanduser().resolve()
        self.path = self.dir / "campaign.json"
        self.ws = self.dir / "ws"

    def load(self):
        try:
            return json.loads(self.path.read_text())
        except OSError:
            return {"kind": KIND, "schema_version": 1, "campaign_id": f"dell-{int(time.time())}", "cells": []}

    def save(self, doc):
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        os.replace(temp, self.path)


def installed_models(client):
    return {m["name"]: m for m in client.get_json("/api/tags").get("models") or []}


# ------------------------------------------------------------------ prepare

def build_cell(campaign, cell):
    """An independent clone with its own synthetic origin, made by the session workspace manager."""
    cell_dir = campaign.dir / "cells" / cell["cell_id"]
    origin = campaign.ws / "origins" / f"{cell['cell_id']}.git"
    for leftover in (cell_dir, origin, campaign.ws / "sessions" / cell["cell_id"]):
        if leftover.exists():
            shutil.rmtree(leftover)
    cell_dir.mkdir(parents=True, mode=0o700)
    origin.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if cell["task"] == SUITE:
        state = coding.prepare(cell_dir)
        (cell_dir / "origin.git").rename(origin)
        shutil.rmtree(cell_dir / "repo")
        base = state["base_commit"]
    else:
        seed = cell_dir / "seed"
        exercises.write_files(seed, exercises.EXERCISES[cell["task"]]["files"])
        coding.git(seed, "init", "-q")
        coding.git(seed, "add", "-A")
        coding.git(seed, "commit", "-q", "-m", "Synthetic exercise")
        coding.git(cell_dir, "clone", "-q", "--bare", str(seed), str(origin))
        base = coding.git(seed, "rev-parse", "HEAD")
        shutil.rmtree(seed)
    (cell_dir / "origin.git").symlink_to(origin)
    repository = cell["cell_id"]
    policy = {"repositories": {repository: {"url": str(origin), "default_branch": "main"}},
              "projects": {"qualification": {"repositories": [repository]}}}
    manager = workspaces.Manager(campaign.ws, policy)
    manager.provision(cell["cell_id"], "qualification", branch="qualification/work")
    repo = campaign.ws / "sessions" / cell["cell_id"] / "repositories" / repository
    (cell_dir / "repo").symlink_to(repo)
    cell.update(workspace=str(repo), repository=repository, origin=str(origin), base_revision=base,
                branch="qualification/work")


def archive_workspace(campaign, cell):
    """Move a used workspace and its origin into the cell directory, out of every later session's sight."""
    cell_dir = campaign.dir / "cells" / cell["cell_id"]
    for link, source in (("repo", Path(cell["workspace"])), ("origin.git", Path(cell["origin"]))):
        if source.is_dir() and not source.is_symlink():
            if (cell_dir / link).is_symlink():
                (cell_dir / link).unlink()
            shutil.move(str(source), str(cell_dir / link))
    shutil.rmtree(campaign.ws / "sessions" / cell["cell_id"], ignore_errors=True)


def rebuild(campaign, cell):
    """Start a cell again in a fresh workspace, keeping everything from the earlier attempt."""
    cell_dir = campaign.dir / "cells" / cell["cell_id"]
    if cell_dir.exists():
        archive_workspace(campaign, cell)
        number = 1
        while (kept := cell_dir.with_name(f"{cell_dir.name}.attempt-{number}")).exists():
            number += 1
        cell_dir.rename(kept)
    build_cell(campaign, cell)
    cell.update(state="pending", session_id=None, result=None, error=None, last_skip=None)


def prepare(campaign, client, *, limit, rounds, context, models=None, tasks=None, order="task-first"):
    doc = campaign.load()
    installed = installed_models(client)
    known = {c["cell_id"] for c in doc["cells"]}
    added = []
    for model, task, number in matrix([m for m in (models or PRIORITY) if m in installed], tasks, rounds, order=order):
        identity = cell_id(model, task, number, context)
        if len(added) >= limit or identity in known:
            continue
        info = installed[model]
        cell = {"cell_id": identity, "model": model, "digest": info["digest"], "size_bytes": info.get("size"),
                "quantization": (info.get("details") or {}).get("quantization_level"), "task": task, "round": number,
                "context": context, "state": "pending"}
        build_cell(campaign, cell)
        doc["cells"].append(cell)
        added.append(identity)
        doc.update(endpoint=client.base, sessions_root=str(campaign.ws / "sessions"))
        campaign.save(doc)
    doc.update(endpoint=client.base, sessions_root=str(campaign.ws / "sessions"))
    campaign.save(doc)
    return {"added": added, "missing_models": sorted(set(models or PRIORITY) - set(installed)),
            "pending": sum(c["state"] == "pending" for c in doc["cells"])}


# ------------------------------------------------------------------ one session

def authorized(state, cell):
    try:
        uids = authz.trusted_uids({"ROOTEDOPS_AUTHZ_ISSUER_UIDS": state["issuer_uids"]})
        record = authz.select(authz.load_registry(state["registry"], uids), host_id=state["host_id"],
                              workspace=cell["workspace"])
        authz.check_current(record)
    except authz.Refused as exc:
        return exc.code
    return None


def verify_confinement(home, model, endpoint, since):
    """Read the config the session's OpenCode server was actually given. Anything but local-only is a failure."""
    for path in Path(home, ".omnigent").glob("opencode-native/*/xdg-config/opencode/opencode.json"):
        if path.stat().st_mtime < since:
            continue
        config = json.loads(path.read_text())
        provider = (config.get("providers") or {}).get(stack.PROVIDER) or {}
        ok = (list(config.get("providers") or {}) == [stack.PROVIDER]
              and config.get("model") == f"{stack.PROVIDER}/{model}"
              and (provider.get("settings") or {}).get("baseURL") == endpoint + "/v1"
              and [(p["resource"], p["effect"]) for p in config.get("policies") or []]
              == [("*", "deny"), (stack.PROVIDER, "allow")]
              and "mcp" not in config)
        return ok
    return None


class Session:
    def __init__(self, api, settings, *, sleep=time.sleep, clock=time.monotonic):
        self.api, self.settings, self.sleep, self.clock = api, settings, sleep, clock
        self.id, self.declined = None, 0

    def create(self, state, cell):
        status, body = self.api.call("POST", "/v1/sessions", {
            "agent_id": state["agent_id"], "host_id": state["host_id"], "workspace": cell["workspace"],
            "model_override": f"{stack.PROVIDER}/{cell['model']}", "title": f"qualify {cell['cell_id']}"})
        if status != 201:
            raise CampaignError("session_refused", json.dumps(body)[:300])
        self.id = body["id"]
        return self.id

    def snapshot(self):
        status, body = self.api.call("GET", f"/v1/sessions/{self.id}")
        return body if status == 200 else None

    def send(self, text):
        status, body = self.api.call("POST", f"/v1/sessions/{self.id}/events", {
            "type": "message", "data": {"role": "user", "content": [{"type": "input_text", "text": text}]}})
        if status not in (200, 201, 202):
            raise CampaignError("prompt_refused", json.dumps(body)[:300])

    @staticmethod
    def stop_session(api, identity):
        for kind in ("interrupt", "stop_session"):
            api.call("POST", f"/v1/sessions/{identity}/events", {"type": kind, "data": {}})

    def stop(self):
        self.stop_session(self.api, self.id)

    def turn(self, text, samples, sample_resources, *, poll, settle):
        """Send one prompt and supervise it. Returns ``completed``, ``failed`` or a watchdog reason."""
        before = self.snapshot() or {}
        seen = {i.get("id") for i in before.get("items") or []}
        self.send(text)
        stable_since, previous = None, None
        while True:
            self.sleep(poll)
            current = self.snapshot()
            items = [i for i in (current or {}).get("items") or [] if i.get("id") not in seen]
            progress = len(json.dumps(items))
            samples.append(dict(sample_resources(), t=self.clock(), progress=progress))
            healthy, reason = watchdog.assess(samples, settings=self.settings)
            if not healthy:
                return reason
            if current is None:
                continue
            for waiting in current.get("pending_elicitations") or []:      # nothing is approved unattended
                identity = waiting.get("elicitation_id") or (waiting.get("params") or {}).get("elicitationId")
                self.api.call("POST", f"/v1/sessions/{self.id}/elicitations/{identity}/resolve", {"action": "decline"})
                self.declined += 1
            if current.get("status") == "failed" or any(i.get("type") == "error" for i in items):
                return "failed"
            stable_since = stable_since if progress == previous and current.get("status") == "idle" else self.clock()
            previous = progress
            answered = items and items[-1].get("type") == "message" and (items[-1].get("data") or {}).get("role") == "assistant"
            if current.get("status") == "idle" and (answered and self.clock() - stable_since >= settle
                                                    or len(items) > 1 and self.clock() - stable_since >= 10 * settle):
                return "completed"


def preload(client, model, clock=time.monotonic, *, log=None, cell_id_label="",
            log_interval=DEFAULT_PRELOAD_LOG_INTERVAL):
    """Load without generating, so cold-load time and the server's effective context are observed."""
    start = clock()
    stop_heartbeat = threading.Event()
    heartbeat = None
    if log and log_interval and log_interval > 0:
        def _beat():
            while not stop_heartbeat.wait(log_interval):
                elapsed = round(clock() - start, 1)
                log(f"{cell_id_label}: still preloading {model} ({elapsed}s elapsed)")
        heartbeat = threading.Thread(target=_beat, daemon=True)
        heartbeat.start()
    try:
        client.get_json("/api/chat", {"model": model, "messages": [], "stream": False})
    finally:
        stop_heartbeat.set()
        if heartbeat is not None:
            heartbeat.join(timeout=1.0)
    seconds = round(clock() - start, 1)
    loaded = next((m for m in benchmark.resource_state(client)["loaded"] if m["name"] == model), None)
    return seconds, loaded


def _sanitized_session_error(snapshot):
    """Extract a bounded, secret-free error summary from a session snapshot, if any."""
    if not isinstance(snapshot, dict):
        return None
    err = snapshot.get("last_task_error")
    if isinstance(err, dict) and (err.get("code") or err.get("message")):
        return {"code": str(err.get("code") or "")[:80], "message": str(err.get("message") or "")[:300]}
    for item in reversed(snapshot.get("items") or []):
        if isinstance(item, dict) and item.get("type") == "error":
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            return {"code": str(data.get("code") or item.get("code") or "session_error")[:80],
                    "message": str(data.get("message") or item.get("message") or "")[:300]}
    return None


def wait_for_cleanup(client, *, allowed_models, max_wait, poll, deadline, log, sleep=time.sleep,
                     clock=time.monotonic):
    """After a known failed/interrupted cell of this campaign, wait boundedly for its in-flight request to drain.

    Never admits concurrent inference and never terminates unrelated work: if another model appears, stops
    immediately; if the request is still in flight after ``max_wait`` or ``deadline``, returns busy without
    touching the server.
    """
    start = clock()
    wait_until = start + max(0.0, float(max_wait))
    if deadline is not None:
        wait_until = min(wait_until, deadline)
    first = True
    while True:
        now_t = clock()
        if not first:
            current = benchmark.resource_state(client)
            others = [m["name"] for m in current["loaded"] if m["name"] not in allowed_models]
            if others:
                log(f"the Dell is in use by another model ({others}); stopping, cells stay pending")
                return "dell_in_use_by_other_model", current
            if not current["busy"]:
                waited = round(now_t - start, 1)
                log(f"previous in-flight request cleared after {waited}s; resuming pending cells")
                return "cleared", current
        first = False
        if deadline is not None and now_t >= deadline:
            log("time budget reached while waiting for prior request cleanup; remaining cells stay pending")
            return "time_budget_reached", None
        if now_t >= wait_until:
            log(f"prior request still in flight after {round(now_t - start, 1)}s bounded wait; stopping without "
                "terminating it, cells stay pending")
            return "dell_busy_after_wait", None
        step = min(max(0.0, float(poll)), max(0.0, wait_until - now_t))
        log(f"waiting for prior failed/interrupted request to finish draining ({round(now_t - start, 1)}s/"
            f"{round(wait_until - start, 1)}s)")
        sleep(step)


def unload(endpoint, model):
    """Release the model this run loaded after an unhealthy run. The only request here that changes residency."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    body = json.dumps({"model": model, "keep_alive": 0}).encode()
    try:
        opener.open(urllib.request.Request(endpoint + "/api/generate", data=body,
                                           headers={"Content-Type": "application/json"}), timeout=60).close()
    except OSError:
        pass


def record_observation(store, campaign_id, cell, result, evidence_path, host):
    outcome = {"passed": "success", "failed": "failure", "unhealthy": "abandoned"}[result["state"]]
    task_type = "code_change" if cell["task"] == SUITE else exercises.EXERCISES[cell["task"]]["task_type"]
    category = "development" if cell["task"] == SUITE else exercises.EXERCISES[cell["task"]]["category"]
    record = {
        "kind": observations.perf.KIND, "schema_version": observations.perf.SCHEMA_VERSION,
        "record_id": f"{campaign_id}:{cell['cell_id']}",
        "worker": {"worker_id": f"dell/opencode-native/{cell['model']}", "harness": "opencode-native",
                   "model": cell["model"], "provider": stack.PROVIDER},
        "task_type": task_type, "result_source": "verified",
        "verifier": f"rootedops-grader:ai_dell_exercises@{exercises.VERSION}", "outcome": outcome,
        "metrics": {"duration_seconds": result.get("seconds", "unknown"), "tokens_total": "unknown",
                    "review_findings": "unknown", "rework_cycles": "unknown",
                    "tests_passed_first_run": "unknown"},
        "recovery_events": ["interrupted"] if result["state"] == "unhealthy" else [],
        "evidence_ref": "sha256:" + hashlib.sha256(Path(evidence_path).read_bytes()).hexdigest(),
        "observed_at": utc_now(), "category": category, "task": cell["task"], "model_digest": cell["digest"],
        "quantization": cell.get("quantization"), "context": result.get("context"), "worker_host": host,
        "score": result.get("score"), "reasoning_review": result.get("reasoning_review"),
        "resources": result.get("resources"), "stop_reason": result.get("reason"),
    }
    return store.retain(record, provenance={"campaign": campaign_id})


def run_cell(campaign, doc, cell, *, client, state, settings, telemetry, poll, settle, store, log,
             sleep=time.sleep, clock=time.monotonic, preload_log_interval=DEFAULT_PRELOAD_LOG_INTERVAL):
    """One supervised cell. Returns the result; ``deferred`` results leave the cell pending."""
    sample = telemetry()
    resident = {m["name"]: m["size_bytes"] for m in benchmark.resource_state(client)["loaded"]}
    admitted, why, detail = watchdog.admit(cell["size_bytes"], cell["context"], sample,
                                           resident_bytes=sum(resident.values()), settings=settings)
    if not admitted:
        return {"state": "deferred", "reason": why, "admission": detail}
    if cell["size_bytes"] / watchdog.GIB >= NEEDS_WATCHDOG_HISTORY_GIB and \
            not any(c["state"] in ("passed", "failed") for c in doc["cells"]):
        return {"state": "deferred", "reason": "watchdog_not_yet_established"}
    size_gib = round(cell["size_bytes"] / watchdog.GIB, 1) if cell.get("size_bytes") else None
    log(f"{cell['cell_id']}: preloading {cell['model']} (required_context={cell['context']}, size_gib={size_gib})")
    load_seconds, loaded = preload(client, cell["model"], clock=clock, log=log, cell_id_label=cell["cell_id"],
                                   log_interval=preload_log_interval)
    log(f"{cell['cell_id']}: preload finished in {load_seconds}s "
        f"(effective_context={loaded and loaded.get('context_length')}, "
        f"vram_bytes={loaded and loaded.get('size_vram_bytes')})")
    if not loaded or (loaded.get("context_length") or 0) < cell["context"]:
        return {"state": "deferred", "reason": "context_insufficient",
                "effective_context": loaded and loaded.get("context_length"), "required": cell["context"]}

    api = stack.Api(state["url"])
    session = Session(api, settings, sleep=sleep, clock=clock)
    since = time.time() - 1
    started = clock()
    cell.update(state="running", started_at=utc_now(), session_id=session.create(state, cell))
    campaign.save(doc)

    for _ in range(int(max(1, 180 / max(poll, 0.5)))):
        confined = verify_confinement(state["home"], cell["model"], state["endpoint"], since)
        if confined is not None:
            break
        sleep(poll)
    if confined is not True:
        session.stop()
        raise CampaignError("confinement_unverified",
                            "the session was not given a local-only provider configuration; nothing was sent")

    peaks = {"min_available_bytes": None, "max_pages_per_s": None, "size_bytes": loaded["size_bytes"],
             "size_vram_bytes": loaded["size_vram_bytes"]}

    def sample_resources():
        current = telemetry()
        if not current:
            return {"available_bytes": None, "pages_per_s": None}
        available, pages = current["available_bytes"], current.get("pages_per_s")
        peaks["min_available_bytes"] = min(filter(None, [peaks["min_available_bytes"], available]))
        if pages is not None:
            peaks["max_pages_per_s"] = max(pages, peaks["max_pages_per_s"] or 0)
        return {"available_bytes": available, "pages_per_s": pages}

    repo = Path(cell["workspace"])
    cell_dir = campaign.dir / "cells" / cell["cell_id"]
    prompts = [coding.PROMPTS[s].format(repo=repo) for s in coding.STAGES] if cell["task"] == SUITE else \
        [f"You are working in the Git repository at {repo}.\n\n{exercises.EXERCISES[cell['task']]['prompt']}"]
    samples, outcome = [], "completed"
    for number, prompt in enumerate(prompts, 1):
        outcome = session.turn(prompt, samples, sample_resources, poll=poll, settle=settle)
        log(f"{cell['cell_id']}: prompt {number}/{len(prompts)} {outcome}")
        if outcome != "completed":
            break
    seconds = round(clock() - started, 1)
    final = session.snapshot() or {}
    session.stop()
    if outcome not in ("completed", "failed"):
        unload(state["endpoint"], cell["model"])
    graded = exercises.grade_sandboxed(cell["task"], repo=repo, cell_dir=cell_dir,
                                       extra=[cell["origin"]])
    result = {"state": ("passed" if graded["passed"] else "failed") if outcome == "completed" else
              "failed" if outcome == "failed" else "unhealthy",
              "reason": outcome, "session_status": final.get("status"),
              "session_error": _sanitized_session_error(final),
              "seconds": seconds, "cold_load_s": load_seconds,
              "context": loaded.get("context_length"), "resources": peaks, "approvals_declined": session.declined,
              "telemetry": bool(sample), **graded}
    evidence = {"cell": cell, "result": result, "session": {"id": session.id, "items": final.get("items")},
                "recorded_at": utc_now()}
    (cell_dir / "evidence.json").write_text(json.dumps(evidence, indent=1, sort_keys=True) + "\n")
    archive_workspace(campaign, cell)      # the next model must not see this work
    record_observation(store, doc["campaign_id"], cell, result, cell_dir / "evidence.json", state.get("host_name"))
    return result


def pristine(cell):
    """A waiting workspace must be untouched: an earlier session could have written into it."""
    repo = Path(cell["workspace"])
    try:
        return coding.git(repo, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "rev-parse",
                          "HEAD") == cell["base_revision"] and \
            not coding.git(repo, "-c", "core.fsmonitor=false", "status", "--porcelain", "--ignored")
    except (RuntimeError, OSError):
        return False


def run(campaign, client, *, settings, telemetry_url=None, max_cells=None, hours=None, poll=30, settle=60,
        lock_path=None, store_path=None, log=None, sleep=time.sleep, clock=time.monotonic,
        cleanup_wait_seconds=DEFAULT_CLEANUP_WAIT_SECONDS, cleanup_poll_seconds=DEFAULT_CLEANUP_POLL_SECONDS,
        preload_log_interval=DEFAULT_PRELOAD_LOG_INTERVAL):
    log = log or (lambda m: print(f"{utc_now()} {m}", file=sys.stderr, flush=True))
    state = stack.load(campaign.dir / "stack")
    if not state or not all(stack.alive(p) for p in state["processes"].values()):
        raise CampaignError("stack_down", "start it with 'up'")
    doc = campaign.load()
    store = observations.Store(store_path or campaign.dir / "observations")
    deadline = clock() + hours * 3600 if hours else None
    done, last_model, prior_interrupted = [], None, False
    stop_reason, operational_failure = None, False
    with watchdog.resource_lock(lock_path):
        # Holding the lock, a cell still marked running belongs to a supervisor that died.
        for cell in doc["cells"]:
            if cell["state"] == "running":
                if cell.get("session_id"):
                    Session.stop_session(stack.Api(state["url"]), cell["session_id"])
                archive_workspace(campaign, cell)
                cell.update(state="error", error="interrupted", finished_at=utc_now())
                campaign.save(doc)
                last_model = cell["model"]
                prior_interrupted = True
        for cell in doc["cells"]:
            if cell["state"] != "pending":
                continue
            if max_cells is not None and len(done) >= max_cells:
                stop_reason = "max_cells_reached"
                break
            if deadline and clock() >= deadline:
                log("time budget reached; remaining cells stay pending")
                stop_reason = "time_budget_reached"
                break
            refusal = authorized(state, cell)
            if refusal:
                cell["last_skip"] = {"reason": refusal, "at": utc_now()}
                log(f"{cell['cell_id']}: not authorized ({refusal})")
                continue
            allowed_models = {cell["model"]} | ({last_model} if last_model else set())
            current = benchmark.resource_state(client)
            others = [m["name"] for m in current["loaded"] if m["name"] not in allowed_models]
            if others:
                log(f"the Dell is in use ({others}); stopping, cells stay pending")
                stop_reason = "dell_in_use_by_other_model"
                break
            if current["busy"]:
                if prior_interrupted and cleanup_wait_seconds > 0:
                    wait_outcome, current = wait_for_cleanup(
                        client, allowed_models=allowed_models, max_wait=cleanup_wait_seconds,
                        poll=cleanup_poll_seconds, deadline=deadline, log=log, sleep=sleep, clock=clock,
                    )
                    if wait_outcome != "cleared":
                        stop_reason = wait_outcome
                        break
                else:
                    log("the Dell is in use (request in flight); stopping, cells stay pending")
                    stop_reason = "dell_in_use"
                    break
            prior_interrupted = False
            if not pristine(cell):
                cell.update(state="contaminated", finished_at=utc_now())
                campaign.save(doc)
                continue
            try:
                result = run_cell(campaign, doc, cell, client=client, state=state, settings=settings,
                                  telemetry=lambda: watchdog.read_telemetry(telemetry_url), poll=poll, settle=settle,
                                  store=store, log=log, sleep=sleep, clock=clock,
                                  preload_log_interval=preload_log_interval)
            except (CampaignError, OSError, RuntimeError, benchmark.BenchmarkError) as exc:
                code = getattr(exc, "code", type(exc).__name__)
                if cell.get("state") == "running":
                    if cell.get("session_id"):
                        Session.stop_session(stack.Api(state["url"]), cell["session_id"])
                    archive_workspace(campaign, cell)
                cell.update(state="error", error=code, detail=str(exc)[:400], finished_at=utc_now())
                campaign.save(doc)
                log(f"{cell['cell_id']}: {exc}")
                last_model = cell["model"]
                prior_interrupted = True
                if code == "confinement_unverified":
                    raise
                if not client_alive(client):
                    log("the inference server does not answer; stopping")
                    stop_reason = "inference_server_unreachable"
                    operational_failure = True
                    break
                continue
            last_model = cell["model"]
            prior_interrupted = result["state"] != "deferred" and result.get("reason") != "completed"
            if result["state"] == "deferred":
                cell.update(state="pending", last_skip=dict(result, at=utc_now()))
            else:
                cell.update(state=result["state"], result=result, finished_at=utc_now())
                done.append(cell["cell_id"])
            campaign.save(doc)
            log(f"{cell['cell_id']}: {result['state']} ({result['reason']})")
    final_states = counts(campaign.load())
    pending_left = final_states.get("pending", 0)
    if operational_failure:
        campaign_status = "operational_failure"
    elif pending_left > 0:
        campaign_status = "stopped_with_pending"
        if stop_reason is None:
            stop_reason = "pending_cells_unrunnable"
    else:
        campaign_status = "completed"
        stop_reason = stop_reason or "all_cells_finished"
    log(f"campaign run ended: status={campaign_status} stop_reason={stop_reason} "
        f"completed_now={len(done)} pending={pending_left}")
    return {"campaign_status": campaign_status, "stop_reason": stop_reason, "completed_now": done,
            "states": final_states}


def client_alive(client):
    try:
        client.get_json("/api/version")
        return True
    except (OSError, ValueError):
        return False


def counts(doc):
    out = {}
    for cell in doc["cells"]:
        out[cell["state"]] = out.get(cell["state"], 0) + 1
    return out


def report(doc, *, min_runs=coding.DEFAULT_MIN_RUNS):
    groups = {}
    for cell in doc["cells"]:
        if cell["state"] not in FINISHED:
            continue
        category = "development" if cell["task"] == SUITE else exercises.EXERCISES[cell["task"]]["category"]
        groups.setdefault(category, {}).setdefault((cell["model"], cell["digest"], cell["context"]), []).append(cell)
    ranked = {}
    for category, models in sorted(groups.items()):
        rows = []
        for (model, digest, context), cells in models.items():
            results = [c["result"] for c in cells]
            completed = [r for r in results if r.get("reason") == "completed"]
            session_failed = [r for r in results if r.get("reason") == "failed"]
            unhealthy = [r for r in results if r["state"] == "unhealthy"]
            graded = [r for r in results if r["state"] != "unhealthy"]
            seconds = [r["seconds"] for r in completed if r.get("seconds")]
            passes = sum(r["state"] == "passed" for r in results)
            reports_written = sum(1 for r in results if r.get("report_written") is True)
            exec_reliability = round(len(completed) / len(results), 3)
            # Only a finished session that was graded wrong says something about the model. A failed or stalled
            # session is a harness or infrastructure outcome until someone reads its evidence.
            model_failures = sum(r["state"] == "failed" for r in completed)
            execution_failures = len(results) - len(completed)
            rows.append({
                "model": model, "digest": digest[:12], "context": context, "runs": len(results), "passed": passes,
                "sessions_completed": len(completed), "sessions_failed": len(session_failed),
                "unhealthy_runs": len(unhealthy), "reports_written": reports_written,
                "correctness": round(statistics.mean(r["score"] for r in completed), 3) if completed else None,
                "partial_answer_correctness": round(statistics.mean(r["score"] for r in graded), 3) if graded else None,
                "session_execution_reliability": exec_reliability,
                "operational_reliability": exec_reliability,
                "median_seconds": statistics.median(seconds) if seconds else None,
                "reasoning_quality": "pending_independent_review",
                "model_failures": model_failures, "execution_failures": execution_failures,
                "proposal": "failed" if model_failures else "inconclusive" if execution_failures else
                            "passed" if passes >= min_runs and passes == len(results) else "pending"})
        rows.sort(key=lambda r: (-(r["correctness"] or 0), -r["operational_reliability"],
                                 r["median_seconds"] or float("inf")))
        ranked[category] = rows
    return {"kind": KIND + ".report", "min_runs": min_runs, "applies_automatically": False, "categories": ranked,
            "not_finished": {k: v for k, v in counts(doc).items() if k not in FINISHED}}


def parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--dir", default="~/dell-qualification/campaign", help="campaign state, workspaces and evidence")
    p.add_argument("--url", default=os.environ.get("ROOTEDOPS_DELL_OLLAMA_URL"))
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("plan", "prepare"):
        s = sub.add_parser(name)
        s.add_argument("--model", action="append")
        s.add_argument("--task", action="append", choices=all_tasks())
        s.add_argument("--rounds", type=int, default=3)
        s.add_argument("--context", type=int, default=16384, help="required effective context")
        s.add_argument("--limit", type=int, default=20)
        s.add_argument("--order", choices=MATRIX_ORDERS, default="task-first",
                       help="task-first interleaves models per first-pass task; model-first groups by model")
    up = sub.add_parser("up")
    up.add_argument("--omnigent-prefix", default="~/.local/opt/omnigent-v0.24.0")
    up.add_argument("--opencode-bin", default="~/.local/opt/opencode-2.0.32/bin")
    up.add_argument("--registry", default=authz.DEFAULT_REGISTRY)
    up.add_argument("--issuer-uids", default="0")
    up.add_argument("--port", type=int, default=6799)
    up.add_argument("--proxy-port", type=int, default=6798)
    sub.add_parser("down")
    r = sub.add_parser("run")
    r.add_argument("--telemetry-url", default=os.environ.get("ROOTEDOPS_DELL_TELEMETRY_URL"))
    r.add_argument("--max-cells", type=int)
    r.add_argument("--hours", type=float, help="start no new cell after this long")
    r.add_argument("--cell-hours", type=float, default=8)
    r.add_argument("--stall-minutes", type=float, default=120)
    r.add_argument("--reserve-gib", type=float, default=watchdog.DEFAULTS["reserve_gib"])
    r.add_argument("--poll", type=float, default=30)
    r.add_argument("--cleanup-wait-seconds", type=float, default=DEFAULT_CLEANUP_WAIT_SECONDS,
                   help="bounded wait after a failed/interrupted cell for its in-flight request to drain")
    r.add_argument("--cleanup-poll-seconds", type=float, default=DEFAULT_CLEANUP_POLL_SECONDS)
    r.add_argument("--preload-log-interval", type=float, default=DEFAULT_PRELOAD_LOG_INTERVAL)
    r.add_argument("--store", help="worker observation store (default: inside the campaign directory)")
    s = sub.add_parser("retry", help="rebuild cells that ended in error, contaminated or unhealthy")
    s.add_argument("cell", nargs="+")
    sub.add_parser("status")
    sub.add_parser("report")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    campaign = Campaign(args.dir)
    try:
        if args.command == "plan":
            rows = matrix(args.model or list(PRIORITY), args.task, args.rounds, order=args.order)
            out = {"contacts_endpoint": False, "order": args.order, "cells": len(rows),
                   "first": [cell_id(*r, args.context) for r in rows[:args.limit]]}
        elif args.command in ("status", "report", "down"):
            doc = campaign.load()
            if args.command == "down":
                out = {"stopped": stack.down(campaign.dir / "stack")}
            elif args.command == "report":
                out = report(doc)
            else:
                out = {"states": counts(doc), "cells": [
                    {k: c.get(k) for k in ("cell_id", "state", "session_id", "last_skip", "error")}
                    | {"score": (c.get("result") or {}).get("score")} for c in doc["cells"]],
                    "stack": (stack.load(campaign.dir / "stack") or {}).get("url")}
        elif args.command == "retry":
            doc = campaign.load()
            for cell in doc["cells"]:
                if cell["cell_id"] in args.cell and cell["state"] in ("error", "contaminated", "unhealthy"):
                    rebuild(campaign, cell)
            campaign.save(doc)
            out = {"states": counts(doc), "note": "rebuilt cells need a new authorization"}
        else:
            client = benchmark.OllamaClient(args.url)
            if args.command == "prepare":
                out = prepare(campaign, client, limit=args.limit, rounds=args.rounds, context=args.context,
                              models=args.model, tasks=args.task, order=args.order)
            elif args.command == "up":
                for name in ("sessions", "origins"):
                    (campaign.ws / name).mkdir(parents=True, exist_ok=True, mode=0o700)
                state = stack.up(campaign.dir / "stack", endpoint=client.base,
                                 models=sorted(installed_models(client)), omnigent_prefix=args.omnigent_prefix,
                                 opencode_bin=args.opencode_bin, registry=args.registry,
                                 issuer_uids=args.issuer_uids, port=args.port, proxy_port=args.proxy_port,
                                 shared=[campaign.ws / "sessions", campaign.ws / "origins"])
                out = {k: state[k] for k in ("url", "host_id", "host_name", "daemon_pid", "sandboxed")}
            else:
                settings = dict(watchdog.DEFAULTS, cell_seconds=args.cell_hours * 3600,
                                stall_seconds=args.stall_minutes * 60, reserve_gib=args.reserve_gib)
                out = run(campaign, client, settings=settings, telemetry_url=args.telemetry_url,
                          max_cells=args.max_cells, hours=args.hours, poll=args.poll, store_path=args.store,
                          cleanup_wait_seconds=args.cleanup_wait_seconds,
                          cleanup_poll_seconds=args.cleanup_poll_seconds,
                          preload_log_interval=args.preload_log_interval)
                print(json.dumps(out, indent=2, sort_keys=True))
                return 5 if out.get("campaign_status") == "operational_failure" else 0
    except (CampaignError, stack.StackError, watchdog.Busy, benchmark.BenchmarkError) as exc:
        print(json.dumps({"ok": False, "error": getattr(exc, "code", "resource_busy"), "detail": str(exc)}))
        return 5
    except OSError as exc:
        print(json.dumps({"ok": False, "error": "io_error", "detail": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
