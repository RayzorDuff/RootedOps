"""Worker launch page and its broker route on the Omnigent server (RootedOps #368; pinned to 0.24.0).

Omnigent 0.24.0 has no supported way to link to a server page from its
navigation, so one same-origin script tag is added to the web application's HTML.

Adds ``GET /agentworks/launch`` and ``POST /v1/agentworks/{operation}``. The
route only forwards to the broker's launcher socket. It grants nothing: the
broker requires an identity-provider signature over the exact plan. Set
``ROOTEDOPS_LAUNCH_SOCKET`` to enable it; unset, nothing changes.

With it set, the server also refuses an agent its host cannot run, before a plan, at approval and at every runner
launch in a managed workspace (``rootedops_admission``), and deleting a session ends its access
(``rootedops_lifecycle``).
"""

import asyncio
import functools
import importlib.abc
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from urllib.parse import urlsplit

import rootedops_admission as admission
import rootedops_lifecycle as lifecycle_

TARGET = "omnigent.server.app"
UI = Path(__file__).resolve().parent / "launch_ui"
# What a signed-in browser or client may ask. The broker's session lifecycle operations are the server's alone.
OPERATIONS = ("options", "plan", "approve", "bind", "status", "revoke", "request", "request-status")
RECONCILE_EVERY = 60
SESSION_PATCH = re.compile(r"/v1/sessions/([A-Za-z0-9_-]{4,128})")
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                                      "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                                      "form-action 'none'"}


def call(path, op, args, *, timeout=120):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        conn.sendall(json.dumps({"op": op, "args": args}).encode() + b"\n")
        return json.loads(conn.makefile("rb").readline())


NAV_TAG = b'<script src="/agentworks/nav.js" defer></script>'


class NavigationEntry:
    """Adds the "Start a worker" link to web application documents; everything else passes untouched."""

    def __init__(self, app, on_request=None):
        self.app, self.on_request = app, on_request

    async def __call__(self, scope, receive, send):
        if self.on_request and scope["type"] == "http":
            self.on_request(scope)
        headers = dict(scope.get("headers") or ())
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope.get("method") != "GET" or b"text/html" not in headers.get(b"accept", b"")
                or path.startswith(("/v1/", "/api/", "/auth/", "/agentworks/"))):
            return await self.app(scope, receive, send)
        # Ask for the whole, uncompressed document so the tag can be added to it.
        drop = (b"accept-encoding", b"if-none-match", b"if-modified-since", b"range")
        scope = dict(scope, headers=[(k, v) for k, v in scope["headers"] if k not in drop])
        held = {"start": None, "body": b""}

        async def forward(message):
            if message["type"] == "http.response.start":
                sent = dict(message.get("headers") or ())
                if (message["status"] == 200 and sent.get(b"content-type", b"").startswith(b"text/html")
                        and b"content-encoding" not in sent):
                    held["start"] = message
                    return
            elif held["start"] is not None and message["type"] == "http.response.body":
                held["body"] += message.get("body", b"")
                if message.get("more_body"):
                    return
                body, start = held["body"], held["start"]
                held["start"] = None
                if b"</body>" in body:
                    body = body.replace(b"</body>", NAV_TAG + b"</body>", 1)
                kept = [(k, v) for k, v in start["headers"] if k.lower() not in (b"content-length", b"etag")]
                await send(dict(start, headers=kept + [(b"content-length", str(len(body)).encode())]))
                return await send({"type": "http.response.body", "body": body})
            await send(message)

        return await self.app(scope, receive, forward)


def agent_harness(agent_store, agent_cache, agent_id):
    """The harness a new session of this agent would run, or None when it cannot be told."""
    from omnigent.harness_aliases import canonicalize_harness

    agent = agent_store.get(agent_id) if isinstance(agent_id, str) and agent_id else None
    if agent is None or agent.session_id is not None:  # a copy private to one session is not a choice
        return None
    spec = agent_cache.load(agent.id, agent.bundle_location, expand_env=agent.operator_authored).spec
    return canonicalize_harness(spec.executor.harness_kind)


def host_refusal(host_store, user, host_id, harness):
    """Why this user's host cannot start ``harness`` now; None when it can."""
    from omnigent.stores.host_store import host_is_live

    host = host_store.get_host(host_id) if host_store is not None and isinstance(host_id, str) else None
    if host is None or host.user_id != user:
        return "that host is not one of yours"
    if not host_is_live(host):
        return "that host is offline"
    return admission.refusal(harness, host.configured_harnesses)


def reconciler(lifecycle):
    """Start a reconciliation from a request, at most once a minute and never two at a time."""
    state = {"at": 0.0, "running": False}

    async def run():
        try:
            await lifecycle.reconcile()
        finally:
            state["running"] = False

    def trigger(scope=None):
        if lifecycle is not None and scope and scope.get("method") == "PATCH":
            found = SESSION_PATCH.fullmatch(scope.get("path", ""))
            if found:  # possibly an archive; only the persisted flag decides
                lifecycle.watch(found.group(1))
        if lifecycle is None or state["running"] or time.monotonic() - state["at"] < RECONCILE_EVERY:
            return
        state.update(at=time.monotonic(), running=True)
        lifecycle.spawn(run())

    return trigger


def add_routes(app, auth_provider, socket_path, *, stores=None, trigger=None):
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    async def page(request):
        name = {"/agentworks/launch.js": "launch.js", "/agentworks/nav.js": "nav.js"}.get(request.url.path,
                                                                                         "launch.html")
        kind = "text/javascript" if name.endswith(".js") else "text/html"
        return Response((UI / name).read_bytes(), media_type=kind, headers=HEADERS)

    async def operate(request: Request):
        def refuse(status, message):
            return JSONResponse({"error": {"message": message}}, status_code=status, headers=HEADERS)

        if auth_provider is None:
            return refuse(503, "Managed launches need Omnigent authentication to be enabled")
        user = auth_provider.get_user_id(request)
        if user is None:
            return refuse(401, "Sign in to Omnigent first")
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return refuse(403, "Cross-origin requests are not accepted")
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return refuse(415, "Send JSON")
        op = request.path_params["operation"]
        if op not in OPERATIONS:
            return refuse(404, "Unknown operation")
        raw = await request.body()
        try:
            args = json.loads(raw) if len(raw) <= 65536 else None
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return refuse(400, "Send a JSON object of at most 64 KiB")
        if trigger:
            trigger()
        try:
            if stores is not None:
                reason = await incompatible(op, args, user)
                if reason:
                    return refuse(409, "Refused before any access was granted: " + reason)
            reply = await asyncio.to_thread(call, socket_path, "launch-" + op, args)
        except (OSError, ValueError):
            return refuse(502, "The RootedOps broker is unavailable")
        if not reply.get("ok"):
            return refuse(409, reply.get("error") or "Refused")
        return JSONResponse(reply["result"], headers=HEADERS)

    async def incompatible(op, args, user):
        """The agent and host of a launch, checked with Omnigent's own records; what the client claims is replaced."""
        if op == "plan" and not args.get("renew"):
            agent_store, agent_cache, host_store = stores
            args["harness"] = await asyncio.to_thread(agent_harness, agent_store, agent_cache, args.get("agent"))
            return await asyncio.to_thread(host_refusal, host_store, user, args.get("host_id"), args["harness"])
        if op == "approve":  # readiness may have changed since the preview
            reply = await asyncio.to_thread(call, socket_path, "launch-pending", {"state": args.get("state")})
            plan = reply.get("result") or {}
            if reply.get("ok") and plan.get("action") == "create":
                return await asyncio.to_thread(host_refusal, stores[2], user, plan.get("host_id"), plan.get("harness"))
        return None

    # First, so the web application's catch-all route cannot shadow these.
    app.router.routes[0:0] = [Route("/agentworks/launch", page, methods=["GET"]),
                              Route("/agentworks/launch.js", page, methods=["GET"]),
                              Route("/agentworks/nav.js", page, methods=["GET"]),
                              Route("/v1/agentworks/{operation}", operate, methods=["POST"])]


def patch_admission(registry_cls):
    """Refuse a runner launch in a managed workspace for a harness that host cannot run, however it was asked for."""
    original = registry_cls.send_text

    def send_text(self, conn, data):
        from omnigent.errors import ErrorCode, OmnigentError
        from omnigent.harness_aliases import canonicalize_harness
        from omnigent.host.frames import HostLaunchRunnerFrame, decode_host_frame

        frame = decode_host_frame(data)
        if isinstance(frame, HostLaunchRunnerFrame) and admission.is_managed(frame.workspace):
            harness = canonicalize_harness(frame.harness) if frame.harness else None
            reason = admission.refusal(harness, conn.hello.configured_harnesses)
            if reason:
                conn.pending_launches.pop(frame.request_id, None)
                raise OmnigentError(f"RootedOps [incompatible_host]: {reason}", code=ErrorCode.HARNESS_NOT_CONFIGURED)
        return original(self, conn, data)

    registry_cls.send_text = send_text


def _apply(module, socket_path, env=None):
    from omnigent.server.host_registry import HostRegistry
    from omnigent.version import VERSION

    if VERSION != "0.24.0":
        raise RuntimeError(f"unsupported Omnigent {VERSION}: managed launch is verified for 0.24.0 only")
    create_app = module.create_app
    signature = inspect.signature(create_app)
    state = (os.environ if env is None else env).get("ROOTEDOPS_LIFECYCLE_STATE") or lifecycle_.DEFAULT_STATE
    patch_admission(HostRegistry)

    @functools.wraps(create_app)  # other shims inspect the real signature
    def create_app_with_launch(*args, **kwargs):
        bound = signature.bind(*args, **kwargs).arguments
        lifecycle = lifecycle_.Lifecycle(bound["conversation_store"], lifecycle_.Outbox(state),
                                         functools.partial(call, socket_path, timeout=60))
        lifecycle.wrap()
        app = create_app(*args, **kwargs)
        trigger = reconciler(lifecycle)
        add_routes(app, bound.get("auth_provider"), socket_path,
                   stores=(bound["agent_store"], bound["agent_cache"], bound.get("host_store")), trigger=trigger)
        app.add_middleware(NavigationEntry, on_request=trigger)
        return app

    module.create_app = create_app_with_launch


class _Finder(importlib.abc.MetaPathFinder):
    def __init__(self, socket_path):
        self.socket_path = socket_path

    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; managed launch cannot be added")
        loader, run = spec.loader, spec.loader.exec_module

        def exec_module(module):
            run(module)
            _apply(module, self.socket_path)

        loader.exec_module = exec_module
        return spec


def install(env=None):
    path = (os.environ if env is None else env).get("ROOTEDOPS_LAUNCH_SOCKET", "").strip()
    if path and not any(isinstance(f, _Finder) for f in sys.meta_path):
        if TARGET in sys.modules:
            _apply(sys.modules[TARGET], path)
        else:
            sys.meta_path.insert(0, _Finder(path))
    return bool(path)
