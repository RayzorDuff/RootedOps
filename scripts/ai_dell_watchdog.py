#!/usr/bin/env python3
"""Admission and health rules for the shared Dell inference resource (#286). Decisions only; nothing is run here.

Physical memory on the Dell is visible only through the telemetry served by
``scripts/windows/dell-resource-telemetry.ps1`` (forwarded as ``ROOTEDOPS_DELL_TELEMETRY_URL``). Without it, models
too large to be obviously safe are refused rather than tried. A slow run is not a stalled run: a run is unhealthy only
when memory stays below the floor, paging stays high without progress, nothing progresses for the whole stall window,
or the operator's time limit passes.
"""

import contextlib
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import threading
import urllib.request

GIB = 1024 ** 3
LOCK_PATH = "/var/tmp/rootedops-dell-ollama.lock"    # one for every account on the host that reaches the Dell
DEFAULTS = {
    "reserve_gib": 5.0,              # physical memory to keep available (4-6 GiB target, to be calibrated)
    "floor_gib": 3.0,                # below this for sustain_seconds the run is stopped
    "sustain_seconds": 300,
    "paging_pages_per_s": 2000.0,    # Windows \Memory\Pages/sec
    "stall_seconds": 2 * 3600,
    "cell_seconds": 8 * 3600,
    "vram_gib": 4.0,
    "no_telemetry_max_gib": 20.0,    # largest weights admitted when physical memory cannot be seen
    "kv_gib_per_8k": 1.0,            # conservative allowance for KV cache and runtime buffers
    "telemetry_max_age_seconds": 60,
}


class Busy(RuntimeError):
    pass


@contextlib.contextmanager
def resource_lock(path=None):
    """Exclusive, host-wide and cross-account: flock works on a read-only descriptor of another account's file."""
    path = Path(path or os.environ.get("ROOTEDOPS_DELL_LOCK") or LOCK_PATH)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            os.fchmod(fd, 0o644)
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy(f"another Dell assignment holds {path}") from None
        yield
    finally:
        os.close(fd)


def read_telemetry(url, *, now=None, opener=None, max_age=DEFAULTS["telemetry_max_age_seconds"]):
    """The latest Windows sample, or None when unavailable or stale. Never guessed."""
    if not url:
        return None
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        with opener(url, timeout=10) as response:
            sample = json.loads(response.read(1 << 16))
        observed = dt.datetime.fromisoformat(sample["observed_at"].replace("Z", "+00:00"))
        if sample.get("kind") != "rootedops.dell_resource_sample" or abs((now - observed).total_seconds()) > max_age:
            return None
        float(sample["available_bytes"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return sample


class Peaks:
    """Sample telemetry in the background while one request runs; reports the worst values seen."""

    def __init__(self, url, *, interval=5, reader=None):
        self.url, self.interval, self.reader = url, interval, reader or read_telemetry
        self.min_available_bytes = self.max_pages_per_s = self.max_vram_used_mib = None

    def sample(self):
        current = self.reader(self.url)
        if current:
            self.min_available_bytes = min(v for v in (self.min_available_bytes, current["available_bytes"])
                                           if v is not None)
            for name, key in (("max_pages_per_s", "pages_per_s"), ("max_vram_used_mib", "vram_used_mib")):
                if current.get(key) is not None:
                    setattr(self, name, max(current[key], getattr(self, name) or 0))

    def __enter__(self):
        self._stop = threading.Event()

        def loop():
            while True:
                self.sample()
                if self._stop.wait(self.interval):
                    return

        self._thread = threading.Thread(target=loop, daemon=True) if self.url else None
        if self._thread:
            self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=15)
            self.sample()

    def report(self):
        return {k: getattr(self, k) for k in ("min_available_bytes", "max_pages_per_s", "max_vram_used_mib")}


def estimate_gib(size_bytes, context, settings=DEFAULTS):
    return size_bytes / GIB + settings["kv_gib_per_8k"] * context / 8192


def admit(size_bytes, context, sample, *, resident_bytes=0, settings=DEFAULTS):
    """``(admitted, reason, detail)`` for loading a model of this size at this context."""
    need = estimate_gib(size_bytes, context, settings)
    if sample is None:
        if size_bytes / GIB <= settings["no_telemetry_max_gib"]:
            return True, "admitted_without_telemetry", {"estimate_gib": round(need, 1)}
        return False, "telemetry_required", {"estimate_gib": round(need, 1),
                                             "limit_gib": settings["no_telemetry_max_gib"]}
    free = (float(sample["available_bytes"]) + resident_bytes) / GIB     # a resident model is released by a load
    left = free - max(0.0, need - settings["vram_gib"])
    detail = {"estimate_gib": round(need, 1), "available_gib": round(free, 1), "projected_free_gib": round(left, 1),
              "reserve_gib": settings["reserve_gib"]}
    if left < settings["reserve_gib"]:
        return False, "insufficient_memory", detail
    return True, "admitted", detail


def assess(samples, *, settings=DEFAULTS):
    """Judge a run from its samples, oldest first: ``{"t": seconds, "progress": counter, "available_bytes": n|None,
    "pages_per_s": n|None}``. Returns ``(healthy, reason)``."""
    if not samples:
        return True, "no_data"
    last = samples[-1]
    if last["t"] - samples[0]["t"] >= settings["cell_seconds"]:
        return False, "time_limit"

    def sustained(predicate):
        """True when every sample over at least the sustain window satisfies the predicate."""
        start = None
        for s in reversed(samples):
            if not predicate(s):
                break
            start = s["t"]
        return start is not None and last["t"] - start >= settings["sustain_seconds"]

    if sustained(lambda s: s.get("available_bytes") is not None and s["available_bytes"] < settings["floor_gib"] * GIB):
        return False, "memory_floor"
    # Progress does not excuse it: slow work is acceptable, a machine that keeps paging is not (#344).
    if sustained(lambda s: (s.get("pages_per_s") or 0) >= settings["paging_pages_per_s"]):
        return False, "sustained_paging"
    moved = next((s for s in samples if s["progress"] == last["progress"]), last)
    if last["t"] - moved["t"] >= settings["stall_seconds"]:
        return False, "stalled"
    return True, "progressing" if moved["t"] > samples[0]["t"] else "waiting"
