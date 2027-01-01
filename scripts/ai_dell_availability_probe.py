#!/usr/bin/env python3
"""Read-only availability probe for the shared Dell inference resource (#286).

Emits a ``local_health`` observation for ``ai_worker_routing`` keyed by the
shared resource ID, so every execution account that reaches the Dell sees one
resource with one capacity. The probe reads only Ollama's listing endpoints
(``GET /api/tags`` and ``GET /api/ps``); it never calls a generation, chat,
pull, create, copy or delete endpoint, so it spends no inference and changes
nothing. Being reachable is not qualification: eligibility for a capability
comes only from the reviewed ``shared_resources`` qualification in policy.

The endpoint is a private-network or loopback address supplied by the
operator (argument or ``ROOTEDOPS_DELL_OLLAMA_URL``); none is built in.
"""

import argparse
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

KIND = "rootedops.local_health"
READ_PATHS = ("/api/tags", "/api/ps")
TIMEOUT = 5
MAX_RESPONSE = 1024 * 1024
DEFAULT_RESOURCE = "dell-ollama"
POLICY = Path(__file__).resolve().parents[1] / "docs" / "ai" / "worker-routing-policy.json"
SKEW = dt.timedelta(seconds=30)
USABLE = ("available",)  # every other state means "do not dispatch now"


class ProbeError(RuntimeError):
    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def utc_now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def validate_endpoint(url, *, resolver=socket.getaddrinfo):
    """Accept only http(s) to private or loopback addresses; return the base URL."""
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise ProbeError("endpoint_invalid", "an http(s) URL without credentials is required")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ProbeError("endpoint_invalid", "give the server base URL only")
    try:
        infos = resolver(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except OSError:
        raise ProbeError("endpoint_unresolved", "the endpoint host does not resolve") from None
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not (address.is_private or address.is_loopback) or address.is_link_local:
            raise ProbeError("endpoint_not_private", "the Dell is reached only over the private network")
    return f"{parts.scheme}://{parts.netloc}"


def _get(base, path, opener, timeout):
    if path not in READ_PATHS:
        raise ProbeError("path_not_allowed", "the probe only lists models")
    request = urllib.request.Request(base + path, headers={"Accept": "application/json"}, method="GET")
    with opener(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ProbeError("response_too_large", "oversized response")
    return json.loads(body.decode("utf-8"))


def _names(payload):
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise ProbeError("response_invalid", "no model list")
    return sorted({m.get("name") or m.get("model") for m in models if isinstance(m, dict)} - {None})


def _entries(payload):
    return [m for m in payload.get("models") or [] if isinstance(m, dict)]


def probe(base_url, *, resource_id=DEFAULT_RESOURCE, opener=urllib.request.urlopen, timeout=TIMEOUT,
          resolver=socket.getaddrinfo, now=None):
    """Return a local_health observation; failures are observations, not exceptions."""
    now = now or utc_now()
    out = {"kind": KIND, "resource_id": resource_id, "observed_at": now.isoformat(), "healthy": False,
           "models": None, "loaded_models": None, "probe": "ollama_list_only"}
    try:
        base = validate_endpoint(base_url, resolver=resolver)
        tags = _get(base, "/api/tags", opener, timeout)
        out["models"] = _names(tags)
        resident = _get(base, "/api/ps", opener, timeout)
        out["loaded_models"] = _names(resident)
        out["digests"] = {m.get("name") or m.get("model"): m.get("digest") for m in _entries(tags)
                          if m.get("digest")}
        out["resident"] = [{"name": m.get("name") or m.get("model"), "context_length": m.get("context_length"),
                            "expires_at": m.get("expires_at")} for m in _entries(resident)]
        out["healthy"] = True
    except ProbeError as exc:
        out["error"] = exc.code
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        out["error"] = "unreachable" if isinstance(exc, (urllib.error.URLError, OSError)) else "response_invalid"
    return out


def load_config(path):
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
        assert config["schema_version"] == 1 and type(config["enabled"]) is bool
        assert all(isinstance(config[k], str) and config[k] for k in ("resource_id", "model", "timezone"))
        assert type(config["context_tokens"]) is int and config["context_tokens"] > 0
        for window in config["available_windows"] or []:
            assert set(window["days"]) <= set(range(7))
            assert all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", window[k]) for k in ("start", "end"))
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        raise ProbeError("config_invalid", "the Dell configuration is unreadable or malformed") from None
    return config


def _in_window(windows, now):
    """``start`` to ``end`` local time on the listed days (0 is Monday); a window may pass midnight."""
    clock, day = now.strftime("%H:%M"), now.weekday()
    for window in windows:
        start, end = window["start"], window["end"]
        if start <= end:
            if day in window["days"] and start <= clock < end:
                return True
        elif (day in window["days"] and clock >= start) or ((day - 1) % 7 in window["days"] and clock < end):
            return True
    return False


def qualifications(policy_path=POLICY, resource_id=DEFAULT_RESOURCE):
    """The reviewed capability results for the resource; none recorded means none qualified."""
    try:
        resources = json.loads(Path(policy_path).read_text())["shared_resources"]
        return next(r["qualifications"] for r in resources if r["resource_id"] == resource_id)
    except (OSError, ValueError, KeyError, StopIteration):
        return {}


def readiness(observation, config, qualified, *, now=None):
    """Whether the Dell may take work now, kept apart from what it is qualified to do.

    ``state``: disabled, offline, unknown, degraded, busy, outside_window or available. Endpoint health is
    never qualification, and a request that is still within its keep-alive cannot be seen from outside.
    """
    now = now or utc_now()
    found = {"resource_id": config["resource_id"], "model": config["model"],
             "context_tokens": config["context_tokens"], "observed_at": now.isoformat(), "reasons": [],
             "qualifications": dict(qualified),
             "qualified_for": sorted(k for k, v in qualified.items() if v in ("passed", "native_accepted")),
             "hosted_fallback": False}

    def state(name, reason):
        found["state"] = name
        found["reasons"].append(reason)
        return found

    if not config["enabled"]:
        return state("disabled", "not enabled by the operator; nothing was contacted")
    if not observation or not observation.get("healthy"):
        error = (observation or {}).get("error")
        return state("offline" if error == "unreachable" else "unknown", error or "no observation")
    model, resident = config["model"], observation.get("resident") or []
    if model not in (observation.get("models") or []):
        return state("degraded", "the configured model is not installed")
    digest = config.get("model_digest")
    if digest and not str((observation.get("digests") or {}).get(model, "")).startswith(digest):
        return state("degraded", "the installed model differs from the reviewed digest")
    for entry in resident:
        expires = None
        if entry.get("expires_at"):
            try:
                trimmed = re.sub(r"(\.\d{6})\d+", r"\1", entry["expires_at"]).replace("Z", "+00:00")
                expires = dt.datetime.fromisoformat(trimmed)
            except ValueError:
                return state("unknown", "a resident model has an unreadable expiry")
        if expires is not None and expires + SKEW < now:
            return state("busy", "a request is in flight")
        if entry["name"] != model:
            return state("busy", "another model is resident and loading would evict it")
        if (entry.get("context_length") or 0) < config["context_tokens"]:
            return state("degraded", "the resident model's context is smaller than configured")
    windows = config.get("available_windows")
    if windows is not None:
        try:
            local = now.astimezone(ZoneInfo(config["timezone"]))
        except (ValueError, KeyError):
            return state("unknown", "the configured time zone is not known")
        if not _in_window(windows, local):
            return state("outside_window", "reserved for the workstation at this time")
    found["state"] = "available"
    if windows is None:
        found["reasons"].append("no windows configured, so workstation use is not detected")
    if not found["qualified_for"]:
        found["reasons"].append("reachable, but qualified for no capability")
    return found


def as_routing_state(observation):
    """The ``local_health`` entry routing consumes (keyed by shared resource ID)."""
    return {observation["resource_id"]: {k: observation.get(k) for k in
                                         ("observed_at", "healthy", "models", "loaded_models", "error")}}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", default=os.environ.get("ROOTEDOPS_DELL_OLLAMA_URL"),
                   help="private Ollama base URL (default: $ROOTEDOPS_DELL_OLLAMA_URL)")
    p.add_argument("--resource-id", default=DEFAULT_RESOURCE)
    p.add_argument("--config", help="operator Dell configuration: report readiness state and qualification")
    p.add_argument("--routing-state", action="store_true", help="emit the local_health mapping for routing")
    args = p.parse_args(argv)
    if args.config:
        try:
            config = load_config(args.config)
        except ProbeError as exc:
            print(json.dumps({"state": "unknown", "reasons": [exc.code]}))
            return 1
        obs = probe(args.url or config.get("endpoint"), resource_id=config["resource_id"]) \
            if config["enabled"] else None
        found = readiness(obs, config, qualifications(resource_id=config["resource_id"]))
        if args.routing_state:
            entry = dict(as_routing_state(obs)[config["resource_id"]] if obs else
                         {"observed_at": found["observed_at"], "healthy": False, "models": None},
                         healthy=found["state"] in USABLE, state=found["state"])
            found = {config["resource_id"]: entry}
            print(json.dumps(found, indent=2, sort_keys=True))
            return 0 if entry["healthy"] else 1
        print(json.dumps(found, indent=2, sort_keys=True))
        return 0 if found["state"] in USABLE else 1
    obs = probe(args.url, resource_id=args.resource_id)
    print(json.dumps(as_routing_state(obs) if args.routing_state else obs, indent=2, sort_keys=True))
    return 0 if obs["healthy"] else 1


if __name__ == "__main__":
    sys.exit(main())
