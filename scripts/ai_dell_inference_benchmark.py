#!/usr/bin/env python3
"""Repeatable diagnostic benchmark for the shared Dell Ollama inference resource (#286).

Measures performance only. Availability comes from ``ai_dell_availability_probe``
and coding qualification from ``ai_dell_coding_qualification``. The three are
reported as separate properties and none implies another.

Every prompt is synthetic and generated here. A unique nonce at the start of
each prompt prevents Ollama prompt-cache reuse, so a "warm" run means that the
model was already resident, not that the prompt was cached. The same nonce is
the retrieval needle that detects silent context truncation.

Safety:
- only listing endpoints, ``/api/show``, ``/api/chat`` and ``/v1/chat/completions``
  are called. Pull, create, copy, delete, push and explicit unload (``keep_alive``)
  are never sent, so no model is installed, removed or forcibly unloaded.
- ``plan`` contacts nothing. ``run`` first checks that the resource is idle.
  A model that stays loaded after its ``expires_at`` time has a request in
  flight, so the run refuses (``resource_busy``). It also refuses to evict another
  loaded model unless ``--allow-evict`` is given, and holds a host-local lock.
  Cross-account exclusion is the orchestration reservation on ``shared:dell-ollama``.
"""

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import random
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_dell_availability_probe as probe_mod  # noqa: E402
import ai_dell_watchdog as watchdog  # noqa: E402

KIND = "rootedops.dell_inference_benchmark"
SCHEMA_VERSION = 1
DEFAULT_MODEL = "gpt-oss-mac-ai:32k"
DEFAULT_CONTEXTS = (8192, 16384, 32768)
DEFAULT_PROMPT_TOKENS = (512, 4096, 12288)
DEFAULT_PATHS = ("native", "openai")
ALLOWED = {("GET", "/api/tags"), ("GET", "/api/ps"), ("GET", "/api/version"), ("POST", "/api/show"),
           ("POST", "/api/chat"), ("POST", "/v1/chat/completions")}
FORBIDDEN_BODY_KEYS = ("keep_alive",)
HARMONY_LEAK = re.compile(r"<\|(?:start|channel|message|call|end|return)\|>|\bto=functions\.")
CHARS_PER_TOKEN_ESTIMATE = 4.0
SKEW_TOLERANCE = dt.timedelta(seconds=30)
OUTPUT_COUNT = 40
# Suitability classes from the projected duration of one agent turn.
SUITABILITY = (("interactive", 60), ("supervised_batch", 600), ("overnight_low_priority", 3600))
AGENT_TURN = {"prompt_tokens": 18000, "output_tokens": 600}


class BenchmarkError(RuntimeError):
    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


# --------------------------------------------------------------------------- prompts

def nonce_for(seed, index):
    return "NEEDLE-" + hashlib.sha256(f"{seed}:{index}".encode()).hexdigest()[:10].upper()


def synthetic_prompt(target_tokens, nonce, *, seed=0):
    """A deterministic synthetic prompt of roughly ``target_tokens`` tokens.

    The nonce comes first (cache defeat and truncation needle). The question
    comes last, because Ollama truncation keeps the end of an overlong prompt.
    """
    rng = random.Random(f"{seed}:{target_tokens}")
    head = (f"Verification code: {nonce}.\nRemember the verification code. "
            "The following synthetic sensor log is filler and needs no analysis.\n")
    tail = (f"\nEnd of log.\nReply on the first line with only the verification code given at the very "
            f"beginning of this message. On the second line write the integers 1 to {OUTPUT_COUNT} "
            "separated by single spaces. Write nothing else.")
    budget = int(target_tokens * CHARS_PER_TOKEN_ESTIMATE) - len(head) - len(tail)
    lines, used, n = [], 0, 0
    states = ("nominal", "nominal", "nominal", "drift", "fault")
    while used < budget:
        line = (f"record {n:06d}: sensor=s{rng.randrange(100):02d} value={rng.randrange(1000):03d} "
                f"status={rng.choice(states)}")
        lines.append(line)
        used += len(line) + 1
        n += 1
    return head + "\n".join(lines) + tail


TOOL_SPEC = {"type": "function", "function": {
    "name": "read_file", "description": "Read a UTF-8 text file from the workspace.",
    "parameters": {"type": "object", "required": ["path"],
                   "properties": {"path": {"type": "string", "description": "Workspace-relative path"}}}}}
TOOL_PROMPT = "Use the read_file tool to read the file src/app/config.py. Do not answer in prose."
TOOL_EXPECTED = {"name": "read_file", "path": "src/app/config.py"}


# --------------------------------------------------------------------------- transport

class OllamaClient:
    """Minimal client restricted to the allowlisted endpoints."""

    def __init__(self, base_url, *, opener=urllib.request.urlopen, clock=time.monotonic, timeout=1800,
                 resolver=None):
        kwargs = {"resolver": resolver} if resolver else {}
        try:
            self.base = probe_mod.validate_endpoint(base_url, **kwargs)
        except probe_mod.ProbeError as exc:
            raise BenchmarkError(exc.code, exc.detail) from None
        self.opener, self.clock, self.timeout = opener, clock, timeout

    def _request(self, method, path, body=None):
        if (method, path) not in ALLOWED:
            raise BenchmarkError("path_not_allowed", f"{method} {path}")
        if isinstance(body, dict) and any(k in body for k in FORBIDDEN_BODY_KEYS):
            raise BenchmarkError("body_not_allowed", "the benchmark never changes model residency")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        return self.opener(req, timeout=self.timeout)

    def get_json(self, path, body=None):
        with self._request("POST" if body is not None else "GET", path, body) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def stream(self, path, body):
        """Yield ``(seconds_since_send, line)`` for each non-empty response line."""
        start = self.clock()
        with self._request("POST", path, body) as resp:
            for raw in resp:
                line = raw.decode("utf-8").strip()
                if line:
                    yield self.clock() - start, line


# --------------------------------------------------------------------------- resource state

def parse_time(value):
    if not value:
        return None
    value = re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def resource_state(client, now=None):
    now = now or utc_now()
    ps = client.get_json("/api/ps")
    loaded = []
    for m in ps.get("models") or []:
        size, vram = m.get("size") or 0, m.get("size_vram") or 0
        expires = parse_time(m.get("expires_at"))
        loaded.append({
            "name": m.get("name") or m.get("model"), "digest": m.get("digest"),
            "size_bytes": size, "size_vram_bytes": vram,
            "gpu_fraction": round(vram / size, 4) if size else None,
            "context_length": m.get("context_length"),
            "quantization": (m.get("details") or {}).get("quantization_level"),
            "parameter_size": (m.get("details") or {}).get("parameter_size"),
            "expires_at": m.get("expires_at"),
            "in_flight": bool(expires and expires + SKEW_TOLERANCE < now),
        })
    return {"observed_at": now.replace(microsecond=0).isoformat(), "loaded": loaded,
            "busy": any(m["in_flight"] for m in loaded)}


def check_idle(state, model, allow_evict):
    if state["busy"]:
        names = [m["name"] for m in state["loaded"] if m["in_flight"]]
        raise BenchmarkError("resource_busy", f"a request is in flight on {names}; retry when idle")
    others = [m["name"] for m in state["loaded"] if m["name"] != model]
    if others and not allow_evict:
        raise BenchmarkError("other_model_loaded", f"{others} is resident; loading {model} could evict it")


def model_profile(client, model):
    show = client.get_json("/api/show", {"model": model})
    params = {}
    for line in (show.get("parameters") or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            params.setdefault(parts[0], parts[1].strip().strip('"'))
    info = show.get("model_info") or {}
    native_ctx = next((v for k, v in info.items() if k.endswith(".context_length")), None)
    template = show.get("template") or ""
    return {
        "model": model, "capabilities": show.get("capabilities"),
        "configured_num_ctx": int(params["num_ctx"]) if params.get("num_ctx", "").isdigit() else None,
        "native_context_length": native_ctx, "parameters": params,
        "template_sha256": hashlib.sha256(template.encode()).hexdigest() if template else None,
        "template_features": {
            "harmony": "<|start|>" in template and "<|channel|>" in template,
            "reasoning_level": "ThinkLevel" in template,
            "tools": ".Tools" in template,
            "default_reasoning": "medium" if "Reasoning: medium" in template else None,
        },
        "family": (show.get("details") or {}).get("family"),
        "quantization": (show.get("details") or {}).get("quantization_level"),
    }


# --------------------------------------------------------------------------- measurement

def _seconds(ns):
    return round(ns / 1e9, 3) if isinstance(ns, (int, float)) else None


def _rate(count, seconds):
    return round(count / seconds, 2) if count and seconds else None


def grade_answer(text, nonce):
    lines = [x.strip() for x in (text or "").strip().splitlines() if x.strip()]
    counting = " ".join(str(i) for i in range(1, OUTPUT_COUNT + 1))
    return {"needle_recovered": bool(lines) and nonce in lines[0],
            "instruction_followed": any(counting in x for x in lines[1:2])}


def run_native(client, model, prompt, nonce, *, num_ctx, think, num_predict):
    body = {"model": model, "stream": True, "messages": [{"role": "user", "content": prompt}],
            "options": {"num_predict": num_predict, "temperature": 0, "seed": 286}}
    if num_ctx:
        body["options"]["num_ctx"] = num_ctx
    if think is not None:
        body["think"] = think
    first_token = first_answer = None
    content, thinking, final = [], [], {}
    last = 0.0
    for t, line in client.stream("/api/chat", body):
        last = t
        chunk = json.loads(line)
        msg = chunk.get("message") or {}
        if msg.get("thinking"):
            thinking.append(msg["thinking"])
            first_token = first_token if first_token is not None else t
        if msg.get("content"):
            content.append(msg["content"])
            first_token = first_token if first_token is not None else t
            first_answer = first_answer if first_answer is not None else t
        if chunk.get("done"):
            final = chunk
    text = "".join(content)
    out = {
        "ttft_s": round(first_token, 3) if first_token is not None else None,
        "time_to_first_answer_s": round(first_answer, 3) if first_answer is not None else None,
        "wall_s": round(last, 3),
        "total_s": _seconds(final.get("total_duration")),
        "load_s": _seconds(final.get("load_duration")),
        "prompt_tokens": final.get("prompt_eval_count"),
        "prompt_eval_s": _seconds(final.get("prompt_eval_duration")),
        "output_tokens": final.get("eval_count"),
        "output_eval_s": _seconds(final.get("eval_duration")),
        "done_reason": final.get("done_reason"),
        "thinking_chars": len("".join(thinking)), "answer_chars": len(text),
        "harmony_leak": bool(HARMONY_LEAK.search(text)),
    }
    out["prompt_tokens_per_s"] = _rate(out["prompt_tokens"], out["prompt_eval_s"])
    out["output_tokens_per_s"] = _rate(out["output_tokens"], out["output_eval_s"])
    out["warmth"] = "cold" if (out["load_s"] or 0) >= 1.0 else "warm"
    out.update(grade_answer(text, nonce))
    return out


def run_openai(client, model, prompt, nonce, *, think, num_predict):
    body = {"model": model, "stream": True, "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": prompt}], "max_tokens": num_predict,
            "temperature": 0, "seed": 286}
    if isinstance(think, str):
        body["reasoning_effort"] = think
    first_token = first_answer = None
    content, reasoning, usage, finish = [], [], {}, None
    last = 0.0
    for t, line in client.stream("/v1/chat/completions", body):
        last = t
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        chunk = json.loads(data)
        usage = chunk.get("usage") or usage
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason") or finish
            r = delta.get("reasoning") or delta.get("reasoning_content")
            if r:
                reasoning.append(r)
                first_token = first_token if first_token is not None else t
            if delta.get("content"):
                content.append(delta["content"])
                first_token = first_token if first_token is not None else t
                first_answer = first_answer if first_answer is not None else t
    text = "".join(content)
    out = {
        "ttft_s": round(first_token, 3) if first_token is not None else None,
        "time_to_first_answer_s": round(first_answer, 3) if first_answer is not None else None,
        "wall_s": round(last, 3), "total_s": round(last, 3), "load_s": None,
        "prompt_tokens": usage.get("prompt_tokens"), "prompt_eval_s": None,
        "output_tokens": usage.get("completion_tokens"),
        "output_eval_s": round(last - first_token, 3) if first_token is not None else None,
        "done_reason": finish, "thinking_chars": len("".join(reasoning)), "answer_chars": len(text),
        "harmony_leak": bool(HARMONY_LEAK.search(text)),
        # Prompt processing is not separately reported; TTFT bounds it from above.
        "prompt_tokens_per_s": _rate(usage.get("prompt_tokens"), first_token),
    }
    out["output_tokens_per_s"] = _rate(out["output_tokens"], out["output_eval_s"])
    out["warmth"] = "unknown"
    out.update(grade_answer(text, nonce))
    return out


def tool_probe(client, path, model, *, num_ctx, think):
    """One non-streaming request with one function tool; checks the structured call."""
    if path == "native":
        body = {"model": model, "stream": False, "tools": [TOOL_SPEC],
                "messages": [{"role": "user", "content": TOOL_PROMPT}],
                "options": {"num_predict": 512, "temperature": 0, "seed": 286}}
        if num_ctx:
            body["options"]["num_ctx"] = num_ctx
        if think is not None:
            body["think"] = think
        resp = client.get_json("/api/chat", body)
        msg = resp.get("message") or {}
        calls = msg.get("tool_calls") or []
        args = [(c.get("function") or {}).get("arguments") for c in calls]
    else:
        body = {"model": model, "stream": False, "tools": [TOOL_SPEC], "max_tokens": 512,
                "messages": [{"role": "user", "content": TOOL_PROMPT}], "temperature": 0, "seed": 286}
        if isinstance(think, str):
            body["reasoning_effort"] = think
        resp = client.get_json("/v1/chat/completions", body)
        msg = ((resp.get("choices") or [{}])[0]).get("message") or {}
        calls = msg.get("tool_calls") or []
        args = []
        for c in calls:
            raw = (c.get("function") or {}).get("arguments")
            try:
                args.append(json.loads(raw) if isinstance(raw, str) else raw)
            except ValueError:
                args.append({"_unparsed": raw})
    names = [(c.get("function") or {}).get("name") for c in calls]
    content = msg.get("content") or ""
    ok = (len(calls) == 1 and names[0] == TOOL_EXPECTED["name"] and isinstance(args[0], dict)
          and args[0].get("path") == TOOL_EXPECTED["path"])
    return {"structured_call": bool(calls), "call_count": len(calls), "names": names,
            "arguments_valid": ok, "harmony_leak": bool(HARMONY_LEAK.search(content)),
            "content_chars": len(content), "passed": ok and not HARMONY_LEAK.search(content)}


def run_harness(name, command, model, prompt, nonce, *, timeout, runner=subprocess.run, clock=time.monotonic):
    """Time an external harness (OpenCode, Omnigent CLI) on the same synthetic prompt."""
    with tempfile.TemporaryDirectory(prefix="dell-bench-") as tmp:
        prompt_file = Path(tmp) / "prompt.txt"
        prompt_file.write_text(prompt)
        argv = [part.format(prompt_file=prompt_file, model=model, prompt=prompt)
                for part in shlex.split(command)]
        start = clock()
        try:
            proc = runner(argv, capture_output=True, text=True, timeout=timeout, cwd=tmp)
            code, stdout = proc.returncode, proc.stdout or ""
        except subprocess.TimeoutExpired:
            code, stdout = "timeout", ""
        wall = round(clock() - start, 3)
    graded = grade_answer(_last_answer_block(stdout, nonce), nonce)
    return {"harness": name, "exit": code, "wall_s": wall, "answer_chars": len(stdout),
            "harmony_leak": bool(HARMONY_LEAK.search(stdout)), **graded}


def _last_answer_block(stdout, nonce):
    idx = stdout.rfind(nonce)
    return stdout[idx:] if idx >= 0 else stdout


# --------------------------------------------------------------------------- planning

def parse_target(text):
    model, _, ctx = text.partition("@")
    return {"model": model, "num_ctx": int(ctx) if ctx else None}


def build_plan(args, profiles=None):
    """The run matrix. ``profiles`` (from /api/show) resolves which OpenAI runs are possible."""
    profiles = profiles or {}
    targets = [parse_target(t) for t in args.target] if args.target else \
        [{"model": DEFAULT_MODEL, "num_ctx": c} for c in DEFAULT_CONTEXTS]
    runs, index = [], 0
    for tgt in targets:
        prof = profiles.get(tgt["model"], {})
        effective = tgt["num_ctx"] or prof.get("configured_num_ctx")
        for path in args.paths:
            skip = None
            if path == "openai" and tgt["num_ctx"] and prof and tgt["num_ctx"] != prof.get("configured_num_ctx"):
                skip = "openai_compat_cannot_set_num_ctx"
            sizes = list(args.prompt_tokens)
            if args.overflow and effective:
                sizes.append(int(effective * 1.25))
            for size in sizes:
                overflow = bool(effective and size + args.num_predict > effective)
                for rep in range(args.repeat):
                    s = skip
                    if not s and overflow and not (args.overflow and size == sizes[-1]):
                        s = "exceeds_context"
                    runs.append({"index": index, "kind": "generation", "path": path, "model": tgt["model"],
                                 "num_ctx": tgt["num_ctx"], "effective_ctx": effective, "prompt_tokens": size,
                                 "repeat": rep, "overflow_probe": overflow, "skip": s})
                    index += 1
            if args.tool_probe:
                runs.append({"index": index, "kind": "tool_probe", "path": path, "model": tgt["model"],
                             "num_ctx": tgt["num_ctx"], "effective_ctx": effective, "skip": skip})
                index += 1
    for spec in args.harness or []:
        name, _, command = spec.partition("=")
        for size in args.harness_prompt_tokens:
            runs.append({"index": index, "kind": "harness", "harness": name, "command": command,
                         "model": args.harness_model or (targets[0]["model"]), "prompt_tokens": size,
                         "skip": None})
            index += 1
    return runs


# --------------------------------------------------------------------------- summary

def _median(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(values), 3) if values else None


def classify_suitability(prompt_rate, output_rate, turn=AGENT_TURN):
    """Project one agent turn from measured rates. Performance only, never qualification."""
    if not prompt_rate or not output_rate:
        return {"class": "unmeasured", "projected_turn_s": None, "assumed_turn": turn}
    seconds = turn["prompt_tokens"] / prompt_rate + turn["output_tokens"] / output_rate
    cls = next((name for name, limit in SUITABILITY if seconds <= limit), "unsuitable")
    return {"class": cls, "projected_turn_s": round(seconds, 1), "assumed_turn": turn}


def summarize(results):
    groups = {}
    for r in results:
        if r.get("kind") != "generation" or r.get("skip") or "error" in r:
            continue
        key = (r["path"], r["model"], r["effective_ctx"])
        groups.setdefault(key, []).append(r)
    summary = []
    for (path, model, ctx), rows in sorted(groups.items(), key=lambda kv: str(kv[0])):
        normal = [r for r in rows if not r.get("overflow_probe")]
        warm = [r for r in normal if r.get("warmth") != "cold"]
        cold = [r for r in normal if r.get("warmth") == "cold"]
        prompt_rate = _median(r.get("prompt_tokens_per_s") for r in warm)
        output_rate = _median(r.get("output_tokens_per_s") for r in warm)
        overflow = [r for r in rows if r.get("overflow_probe")]
        summary.append({
            "path": path, "model": model, "effective_ctx": ctx, "runs": len(rows),
            "cold_load_s": _median(r.get("load_s") for r in cold),
            "cold_ttft_s": _median(r.get("ttft_s") for r in cold),
            "warm_ttft_s": _median(r.get("ttft_s") for r in warm),
            "warm_prompt_tokens_per_s": prompt_rate, "warm_output_tokens_per_s": output_rate,
            "warm_total_s": _median(r.get("total_s") for r in warm),
            "needle_recovery_rate": round(sum(r.get("needle_recovered", False) for r in normal) / len(normal), 2)
            if normal else None,
            "length_stops": sum(r.get("done_reason") == "length" for r in rows),
            "harmony_leaks": sum(bool(r.get("harmony_leak")) for r in rows),
            "truncation_observed": any(not r.get("needle_recovered") for r in overflow) if overflow else None,
            "suitability": classify_suitability(prompt_rate, output_rate),
        })
    return summary


def evidence(runs, results, *, profiles, initial_state, availability, args, started, finished):
    return {
        "kind": KIND, "schema_version": SCHEMA_VERSION, "resource_id": args.resource_id,
        "started_at": started, "finished_at": finished,
        "properties": {
            "availability": availability,
            "performance": "measured" if any("error" not in r and not r.get("skip") for r in results)
            else "not_measured",
            "coding_qualification": "not_assessed",
        },
        "settings": {"think": args.think, "num_predict": args.num_predict, "repeat": args.repeat,
                     "prompt_tokens": list(args.prompt_tokens), "paths": list(args.paths),
                     "seed": args.seed, "tool_probe": args.tool_probe, "overflow": args.overflow},
        "server": {"ollama_version": initial_state.get("version") if initial_state else None,
                   "initial_state": initial_state},
        "models": profiles, "runs": results, "summary": summarize(results),
    }


# --------------------------------------------------------------------------- execution

@contextlib.contextmanager
def host_lock(path):
    """The Dell is one resource for every account on this host; the campaign supervisor takes the same lock."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    try:
        with watchdog.resource_lock(path):
            yield
    except watchdog.Busy as exc:
        raise BenchmarkError("benchmark_locked", str(exc)) from None


def execute(args, client, *, now=utc_now, runner=subprocess.run, sleep=time.sleep, log=None):
    log = log or (lambda msg: print(msg, file=sys.stderr))
    started = now().replace(microsecond=0).isoformat()
    version = client.get_json("/api/version").get("version")
    state = resource_state(client, now())
    state["version"] = version
    tags = probe_mod._names(client.get_json("/api/tags"))
    targets = {parse_target(t)["model"] for t in (args.target or [DEFAULT_MODEL])}
    missing = sorted(targets - set(tags))
    if missing:
        raise BenchmarkError("model_absent", f"{missing} not installed; the benchmark never pulls models")
    check_idle(state, next(iter(targets)) if len(targets) == 1 else None, args.allow_evict)
    profiles = {m: model_profile(client, m) for m in sorted(targets)}
    sizes = {m.get("name"): m.get("size") for m in client.get_json("/api/tags").get("models") or []}
    runs = build_plan(args, profiles)
    results = []
    for run in runs:
        row = dict(run)
        if run.get("skip"):
            results.append(row)
            continue
        if run["kind"] != "harness":
            current = resource_state(client, now())
            try:
                check_idle(current, run["model"], args.allow_evict)
            except BenchmarkError as exc:
                row["error"] = exc.code
                results.append(row)
                log(f"stopping: {exc}")
                break
            row["resident_before"] = [m["name"] for m in current["loaded"]]
            # Never load something the machine cannot hold: the same admission rule the campaign uses.
            if sizes.get(run["model"]):
                admitted, why, detail = watchdog.admit(
                    sizes[run["model"]], run.get("num_ctx") or 16384, watchdog.read_telemetry(args.telemetry_url),
                    resident_bytes=sum(m.get("size_bytes") or 0 for m in current["loaded"]))
                if not admitted:
                    row.update(skip=why, admission=detail)
                    results.append(row)
                    log(f"[{run['index']}] skipped: {why}")
                    continue
        peaks = watchdog.Peaks(args.telemetry_url if run["kind"] != "harness" else None)
        nonce = nonce_for(args.seed, run["index"])
        try:
            peaks.__enter__()
            if run["kind"] == "generation":
                prompt = synthetic_prompt(run["prompt_tokens"], nonce, seed=args.seed)
                if run["path"] == "native":
                    row.update(run_native(client, run["model"], prompt, nonce, num_ctx=run["num_ctx"],
                                          think=args.think, num_predict=args.num_predict))
                else:
                    row.update(run_openai(client, run["model"], prompt, nonce, think=args.think,
                                          num_predict=args.num_predict))
            elif run["kind"] == "tool_probe":
                row.update(tool_probe(client, run["path"], run["model"], num_ctx=run["num_ctx"],
                                      think=args.think))
            else:
                prompt = synthetic_prompt(run["prompt_tokens"], nonce, seed=args.seed)
                row.pop("command", None)
                row.update(run_harness(run["harness"], run["command"], run["model"], prompt, nonce,
                                       timeout=args.harness_timeout, runner=runner))
            if run["kind"] != "harness":
                after = resource_state(client, now())
                row["gpu_fraction_after"] = next((m["gpu_fraction"] for m in after["loaded"]
                                                  if m["name"] == run["model"]), None)
        except (urllib.error.URLError, OSError, ValueError, BenchmarkError) as exc:
            row["error"] = getattr(exc, "code", type(exc).__name__)
        finally:
            peaks.__exit__(None, None, None)
        if args.telemetry_url:
            row["memory"] = peaks.report()
        results.append(row)
        log(f"[{run['index']}] {run['kind']} {run.get('path', run.get('harness'))} "
            f"{run.get('prompt_tokens', '')} -> {'error ' + str(row['error']) if 'error' in row else 'done'}")
        if args.pause:
            sleep(args.pause)
    finished = now().replace(microsecond=0).isoformat()
    return evidence(runs, results, profiles=profiles, initial_state=state, availability="healthy",
                    args=args, started=started, finished=finished)


def parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=("plan", "run"))
    p.add_argument("--url", default=os.environ.get("ROOTEDOPS_DELL_OLLAMA_URL"))
    p.add_argument("--resource-id", default=probe_mod.DEFAULT_RESOURCE)
    p.add_argument("--target", action="append",
                   help="model[@num_ctx]; repeatable (default: %s at 8K, 16K and 32K)" % DEFAULT_MODEL)
    p.add_argument("--paths", type=lambda s: tuple(s.split(",")), default=DEFAULT_PATHS,
                   help="comma list of native,openai")
    p.add_argument("--prompt-tokens", type=lambda s: tuple(int(x) for x in s.split(",")),
                   default=DEFAULT_PROMPT_TOKENS)
    p.add_argument("--repeat", type=int, default=2, help="runs per cell; the first after a load is cold")
    p.add_argument("--num-predict", type=int, default=512)
    p.add_argument("--think", default="low", help="GPT-OSS reasoning level low|medium|high, or 'none' to omit")
    p.add_argument("--tool-probe", action="store_true", help="add one structured tool-call probe per cell")
    p.add_argument("--overflow", action="store_true", help="add one over-context prompt to detect truncation")
    p.add_argument("--harness", action="append",
                   help="NAME=COMMAND with {prompt_file}, {prompt} and {model} placeholders")
    p.add_argument("--harness-model", help="model string given to harness commands (e.g. dell-ollama/MODEL)")
    p.add_argument("--harness-prompt-tokens", type=lambda s: tuple(int(x) for x in s.split(",")),
                   default=(512,))
    p.add_argument("--harness-timeout", type=int, default=1800)
    p.add_argument("--allow-evict", action="store_true", help="permit displacing another resident model")
    p.add_argument("--pause", type=float, default=0.0, help="seconds between runs")
    p.add_argument("--seed", default="286")
    p.add_argument("--telemetry-url", default=os.environ.get("ROOTEDOPS_DELL_TELEMETRY_URL"),
                   help="Windows memory telemetry; without it large models are not loaded")
    p.add_argument("--lock-file", default=os.environ.get("ROOTEDOPS_DELL_LOCK") or watchdog.LOCK_PATH)
    p.add_argument("--output", help="write evidence JSON here as well as stdout")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    args.think = None if args.think in ("none", "") else args.think
    bad = set(args.paths) - set(DEFAULT_PATHS)
    if bad:
        parser().error(f"unknown paths {sorted(bad)}")
    if args.command == "plan":
        print(json.dumps({"kind": KIND + ".plan", "contacts_endpoint": False,
                          "note": "OpenAI-compatible cells whose num_ctx differs from the model's configured "
                                  "num_ctx are skipped at run time (openai_compat_cannot_set_num_ctx).",
                          "runs": build_plan(args)}, indent=2))
        return 0
    try:
        client = OllamaClient(args.url)
        with host_lock(args.lock_file):
            doc = execute(args, client)
    except BenchmarkError as exc:
        doc = {"kind": KIND, "schema_version": SCHEMA_VERSION, "resource_id": args.resource_id,
               "observed_at": utc_now().replace(microsecond=0).isoformat(), "refused": exc.code,
               "detail": exc.detail, "properties": {"performance": "not_measured",
                                                     "coding_qualification": "not_assessed"}}
    except (urllib.error.URLError, OSError) as exc:
        doc = {"kind": KIND, "schema_version": SCHEMA_VERSION, "resource_id": args.resource_id,
               "refused": "unreachable", "detail": type(exc).__name__,
               "properties": {"availability": "unreachable", "performance": "not_measured",
                              "coding_qualification": "not_assessed"}}
    text = json.dumps(doc, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(text + "\n")
    print(text)
    return 0 if "refused" not in doc else 2


if __name__ == "__main__":
    sys.exit(main())
