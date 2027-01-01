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
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

KIND = "rootedops.local_health"
READ_PATHS = ("/api/tags", "/api/ps")
TIMEOUT = 5
MAX_RESPONSE = 1024 * 1024
DEFAULT_RESOURCE = "dell-ollama"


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


def probe(base_url, *, resource_id=DEFAULT_RESOURCE, opener=urllib.request.urlopen, timeout=TIMEOUT,
          resolver=socket.getaddrinfo, now=None):
    """Return a local_health observation; failures are observations, not exceptions."""
    now = now or utc_now()
    out = {"kind": KIND, "resource_id": resource_id, "observed_at": now.isoformat(), "healthy": False,
           "models": None, "loaded_models": None, "probe": "ollama_list_only"}
    try:
        base = validate_endpoint(base_url, resolver=resolver)
        out["models"] = _names(_get(base, "/api/tags", opener, timeout))
        out["loaded_models"] = _names(_get(base, "/api/ps", opener, timeout))
        out["healthy"] = True
    except ProbeError as exc:
        out["error"] = exc.code
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        out["error"] = "unreachable" if isinstance(exc, (urllib.error.URLError, OSError)) else "response_invalid"
    return out


def as_routing_state(observation):
    """The ``local_health`` entry routing consumes (keyed by shared resource ID)."""
    return {observation["resource_id"]: {k: observation.get(k) for k in
                                         ("observed_at", "healthy", "models", "loaded_models", "error")}}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", default=os.environ.get("ROOTEDOPS_DELL_OLLAMA_URL"),
                   help="private Ollama base URL (default: $ROOTEDOPS_DELL_OLLAMA_URL)")
    p.add_argument("--resource-id", default=DEFAULT_RESOURCE)
    p.add_argument("--routing-state", action="store_true", help="emit the local_health mapping for routing")
    args = p.parse_args(argv)
    obs = probe(args.url, resource_id=args.resource_id)
    print(json.dumps(as_routing_state(obs) if args.routing_state else obs, indent=2, sort_keys=True))
    return 0 if obs["healthy"] else 1


if __name__ == "__main__":
    sys.exit(main())
