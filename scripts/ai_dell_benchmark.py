#!/usr/bin/env python3
"""Lightweight diagnostic and synthetic benchmark utility for the shared Dell (#195, #286).

Complements Phase 3's read-only ``scripts/ai_dell_availability_probe.py`` (do not
replace or duplicate it). Default operation performs NO inference calls: it
runs only read-only metadata checks (``/api/tags``, ``/api/ps``, ``/api/show``)
to inspect reported context length, runtime size, and VRAM allocation.

Synthetic inference comparisons (direct Ollama ``/api/generate`` vs OpenAI-
compatible ``/v1/chat/completions``) require explicit ``--run-synthetic`` opt-in.
Never modifies the Dell installation, tunnel, systemd service, or model inventory.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

_HERE = Path(__file__).resolve().parent


def _load_probe():
    spec = importlib.util.spec_from_file_location("ai_dell_availability_probe", _HERE / "ai_dell_availability_probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe_mod = _load_probe()

DEFAULT_SYNTHETIC_PROMPT = "Reply with only the single word: OK"
DEFAULT_TIMEOUT = 120
MAX_RESPONSE = 2 * 1024 * 1024


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _json_request(url: str, *, method: str = "GET", payload: dict | None = None,
                  opener=urllib.request.urlopen, timeout: int = DEFAULT_TIMEOUT) -> tuple[dict, float]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.monotonic()
    with opener(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE + 1)
    elapsed = time.monotonic() - t0
    if len(raw) > MAX_RESPONSE:
        raise ValueError("response_too_large")
    return json.loads(raw.decode("utf-8")), elapsed


def analyze_runtime_state(ps_payload: dict, *, reported_omnigent_ctx: int | None = None,
                          reported_omnigent_pct: float | None = None) -> dict:
    """Summarize VRAM offload ratio and context-window discrepancy from /api/ps."""
    models = []
    for entry in (ps_payload or {}).get("models") or []:
        if not isinstance(entry, dict):
            continue
        size = entry.get("size") or 0
        size_vram = entry.get("size_vram") or 0
        vram_ratio = round(size_vram / size, 4) if isinstance(size, (int, float)) and size > 0 else None
        ctx = entry.get("context_length")
        item = {
            "name": entry.get("name") or entry.get("model"),
            "size_bytes": size,
            "size_vram_bytes": size_vram,
            "vram_offload_ratio": vram_ratio,
            "cpu_spill_likely": vram_ratio is not None and vram_ratio < 0.5,
            "ollama_context_length": ctx,
        }
        if reported_omnigent_ctx is not None and reported_omnigent_pct and reported_omnigent_pct > 0:
            implied = round(reported_omnigent_ctx / (reported_omnigent_pct / 100.0))
            item["omnigent_implied_context_window"] = implied
            item["context_mismatch"] = bool(ctx and abs(implied - ctx) > max(4096, int(0.15 * ctx)))
        models.append(item)
    return {"loaded_models": models}


def inspect_dell(base_url: str, *, opener=urllib.request.urlopen, resolver=None) -> dict:
    """Read-only diagnostic inspection via /api/tags and /api/ps (zero inference)."""
    kwargs = {"resolver": resolver} if resolver is not None else {}
    base = probe_mod.validate_endpoint(base_url, **kwargs)
    tags, tags_s = _json_request(base + "/api/tags", opener=opener, timeout=10)
    ps, ps_s = _json_request(base + "/api/ps", opener=opener, timeout=10)
    return {
        "kind": "rootedops.dell_diagnostic",
        "observed_at": utc_now(),
        "inference_executed": False,
        "available_models": sorted(
            {m.get("name") or m.get("model") for m in (tags.get("models") or []) if isinstance(m, dict)} - {None}
        ),
        "tags_latency_seconds": round(tags_s, 3),
        "ps_latency_seconds": round(ps_s, 3),
        "runtime": analyze_runtime_state(ps),
    }


def benchmark_synthetic(base_url: str, model: str, *, prompt: str = DEFAULT_SYNTHETIC_PROMPT,
                        num_predict: int = 32, opener=urllib.request.urlopen,
                        resolver=None, timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Run bounded synthetic comparisons across direct Ollama and OpenAI-compat APIs."""
    kwargs = {"resolver": resolver} if resolver is not None else {}
    base = probe_mod.validate_endpoint(base_url, **kwargs)
    results = {"kind": "rootedops.dell_benchmark", "observed_at": utc_now(), "model": model,
               "inference_executed": True, "runs": {}}

    # 1. Direct Ollama /api/generate
    try:
        resp, elapsed = _json_request(
            base + "/api/generate",
            method="POST",
            payload={"model": model, "prompt": prompt, "stream": False,
                     "options": {"num_predict": int(num_predict)}},
            opener=opener,
            timeout=timeout,
        )
        eval_count = resp.get("eval_count")
        eval_ns = resp.get("eval_duration")
        tps = round(eval_count / (eval_ns / 1e9), 3) if eval_count and eval_ns else None
        results["runs"]["ollama_generate"] = {
            "ok": True,
            "latency_seconds": round(elapsed, 3),
            "eval_count": eval_count,
            "tokens_per_second": tps,
            "response_preview": str(resp.get("response", ""))[:120],
        }
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        results["runs"]["ollama_generate"] = {"ok": False, "error": type(exc).__name__}

    # 2. OpenAI-compatible /v1/chat/completions
    try:
        resp, elapsed = _json_request(
            base + "/v1/chat/completions",
            method="POST",
            payload={"model": model, "messages": [{"role": "user", "content": prompt}],
                     "max_tokens": int(num_predict), "stream": False},
            opener=opener,
            timeout=timeout,
        )
        usage = resp.get("usage") or {}
        comp_tokens = usage.get("completion_tokens")
        tps = round(comp_tokens / elapsed, 3) if comp_tokens and elapsed > 0 else None
        choices = resp.get("choices") or []
        content = ((choices[0].get("message") or {}).get("content", "")) if choices else ""
        results["runs"]["openai_chat_completions"] = {
            "ok": True,
            "latency_seconds": round(elapsed, 3),
            "completion_tokens": comp_tokens,
            "approx_tokens_per_second": tps,
            "response_preview": str(content)[:120],
        }
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        results["runs"]["openai_chat_completions"] = {"ok": False, "error": type(exc).__name__}

    return results


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", default=os.environ.get("ROOTEDOPS_DELL_OLLAMA_URL"),
                   help="private Ollama base URL (default: $ROOTEDOPS_DELL_OLLAMA_URL)")
    p.add_argument("--model", help="exact installed model name (required for --run-synthetic)")
    p.add_argument("--run-synthetic", action="store_true",
                   help="explicitly allow bounded synthetic inference against the private Dell endpoint")
    p.add_argument("--num-predict", type=int, default=32)
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.run_synthetic:
            if not args.model:
                raise probe_mod.ProbeError("model_required", "--model is required with --run-synthetic")
            out = benchmark_synthetic(args.url, args.model, num_predict=args.num_predict, timeout=args.timeout)
        else:
            out = inspect_dell(args.url)
    except probe_mod.ProbeError as exc:
        print(json.dumps({"error": exc.code, "detail": exc.detail}, indent=2, sort_keys=True), file=sys.stderr)
        return 2
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        print(json.dumps({"error": "probe_failed", "detail": type(exc).__name__}, indent=2, sort_keys=True),
              file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
